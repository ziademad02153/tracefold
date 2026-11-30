import {ErrorNotice} from './ErrorNotice'
import {runJob,type Job} from './jobs'
import {JobProgress} from './JobProgress'
import {VerdictNote,type FailureVerdict} from './Verdict'
import {useEffect,useState} from 'react'
import {api} from './api'
import type {ExecutionProfile} from './executionTypes'
import {StatusBadge,statusText,timeLabel,showRun} from './executionUi'
import {downloadText} from './download'

function caseName(id:string){return (id.split('::').at(-1)||id).replace(/^test_/,'').replaceAll('_',' ')}
function shortReason(detail:string){
  const lines=(detail||'').split('\n').map(l=>l.trim()).filter(Boolean)
  const e=[...lines].reverse().find(l=>l.startsWith('E '))
  return (e?e.slice(2):lines.at(-1)||'No details were recorded.').slice(0,220)
}

export function ExecutionResults({profile,runId}:{profile:ExecutionProfile;runId?:string}){
  const run=runId?profile.runs.find(r=>r.id===runId):profile.runs.at(-1)
  const [filter,setFilter]=useState('all')
  const [search,setSearch]=useState(''),[limit,setLimit]=useState(50)
  const [exporting,setExporting]=useState('')
  const [exportMessage,setExportMessage]=useState('')
  const [exportError,setExportError]=useState('')
  const [ghToken,setGhToken]=useState('')
  const [prUrl,setPrUrl]=useState('')
  const [showGhPrompt,setShowGhPrompt]=useState(false)
  const [triageJob,setTriageJob]=useState<Job>()
  const [triageError,setTriageError]=useState('')
  const [localTriage,setLocalTriage]=useState<Record<string,{items:FailureVerdict[]}>>({})

  useEffect(()=>{setLimit(50)},[search,filter,run?.id])
  useEffect(()=>{setFilter(run?.tests.some(t=>t.status!=='passed')?'attention':'all');if(runId&&run)document.getElementById('run-'+run.id)?.scrollIntoView({block:'start'})},[run?.id,runId])

  async function handleDownloadCode(){
    if(!run?.suite_id)return
    setExporting('download');setExportError('');setExportMessage('')
    try{
      const s=await api<{files:{path:string;content:string}[]}>('executions/suites/'+run.suite_id)
      for(const file of s.files||[])downloadText(file.path.split('/').at(-1)||'test_tracefold.py',file.content,'text/x-python')
      setExportMessage(`Downloaded ${s.files?.length||0} test file(s)`)
    }catch(e){setExportError(e instanceof Error?e.message:String(e))}
    finally{setExporting('')}
  }

  async function handleCopyCode(){
    if(!run?.suite_id)return
    setExporting('copy');setExportError('');setExportMessage('')
    try{
      const s=await api<{files:{path:string;content:string}[]}>('executions/suites/'+run.suite_id)
      const content=s.files?.[0]?.content||''
      await navigator.clipboard.writeText(content)
      setExportMessage('Test suite code copied to clipboard!')
    }catch(e){setExportError(e instanceof Error?e.message:String(e))}
    finally{setExporting('')}
  }

  async function handleSaveLocal(){
    if(!run?.suite_id)return
    setExporting('local');setExportError('');setExportMessage('')
    try{
      const res=await api<{success:boolean;target_dir:string;message:string}>('executions/suites/'+run.suite_id+'/export-local',{},'POST')
      setExportMessage(res.message||('Saved to '+res.target_dir))
    }catch(e){setExportError(e instanceof Error?e.message:String(e))}
    finally{setExporting('')}
  }

  async function handlePushGitHub(){
    if(!run?.suite_id)return
    setExporting('github');setExportError('');setExportMessage('')
    try{
      const res=await api<{success:boolean;pr_url:string;pr_number:number;message:string}>('executions/suites/'+run.suite_id+'/export-github',{token:ghToken.trim()||undefined},'POST')
      if(res.pr_url){
        setPrUrl(res.pr_url)
        setExportMessage(res.message||'Pull request opened successfully!')
        setShowGhPrompt(false)
      }
    }catch(e){
      const msg=e instanceof Error?e.message:String(e)
      if(msg.includes('token')||msg.includes('Token'))setShowGhPrompt(true)
      setExportError(msg)
    }finally{setExporting('')}
  }
  if(!run)return <section className="surface empty-state">
    <div className="section-heading">
      <div>
        <p className="eyebrow">Execution inventory</p>
        <h2>{runId ? 'Execution not found' : 'No execution evidence recorded'}</h2>
      </div>
    </div>
    <p>
      {runId ? 'This execution does not belong to this environment snapshot.' : 'Run the automated project pipeline or execute baseline tests to record verified evidence.'}
    </p>
    <div className="action-group" style={{marginTop:'16px'}}>
      <a className="button" href={'#execution/'+profile.id}>Go to pipeline</a>
      <a className="button secondary" href={'#execution/'+profile.id+'/generate'}>Custom test designer</a>
      {profile.runs.length>0&&<a className="button secondary" href={'#execution/'+profile.id+'/'+profile.runs.at(-1)!.id}>Open latest saved result →</a>}
    </div>
  </section>
  const summary=run.summary,attention=run.tests.filter(t=>t.status!=='passed')
  const filtered=run.tests.filter(t=>(filter==='all'||(filter==='attention'?t.status!=='passed':t.status==='passed'))&&t.id.toLowerCase().includes(search.toLowerCase()))
  const visible=filtered.slice(0,limit)
  const index=profile.runs.findIndex(r=>r.id===run.id)+1
  return <section id="repository-evidence" className="results-workspace">
    <article className="surface run-evidence result-overview" id={'run-'+run.id}>
      <div className="section-heading"><div><p className="eyebrow">{run.id===profile.runs.at(-1)?.id?'Latest run':'Earlier run'} · {run.suite_id?'your approved tests and the project’s own':'the project’s own tests'}</p><h2>Run {index}: {run.status==='passed'?'everything works':run.status==='failed'?'some behaviours do not work':statusText(run.status).toLowerCase()}</h2></div><StatusBadge status={run.status}/></div>
      
      <div style={{
        background: run.status==='passed' ? 'var(--success-soft)' : run.status==='failed' ? 'var(--danger-soft)' : 'var(--surface-2)',
        border: `1px solid ${run.status==='passed' ? 'var(--success-line)' : run.status==='failed' ? 'var(--danger-line)' : 'var(--border)'}`,
        color: run.status==='passed' ? 'var(--success)' : run.status==='failed' ? 'var(--danger)' : 'inherit',
        padding: '14px 18px',
        borderRadius: '6px',
        margin: '14px 0',
        display: 'flex',
        justifyContent: 'space-between',
        alignItems: 'center'
      }}>
        <div>
          <h3 style={{margin:0,fontSize:'16px',fontWeight:700}}>
            {run.status==='passed' ? `All ${summary?.total??run.tests.length} tests passed` : `${summary?.failed??1} test${(summary?.failed??1)>1?'s':''} did not pass`}
          </h3>
          <p style={{margin:'4px 0 0 0',fontSize:'13px',color:'var(--muted)'}}>
            {timeLabel(run.completed_at)}
          </p>
        </div>
        <div>
          <span className="badge" style={{fontWeight:700}}>
            {run.status==='passed' ? '100% passed' : `${Math.round(((summary?.passed||0)/(summary?.total||1))*100)}% passed`}
          </span>
        </div>
      </div>

      {summary&&<div className="result-metrics" style={{display:'grid',gridTemplateColumns:'repeat(4, 1fr)',gap:'12px',margin:'16px 0'}}>
        <div style={{background:'var(--surface-raised, var(--surface-2))',padding:'14px',borderRadius:'8px',border:'1px solid var(--border,var(--border))',textAlign:'center'}}>
          <strong style={{fontSize:'24px',display:'block'}}>{summary.total}</strong>
          <span style={{fontSize:'13px',color:'var(--muted,var(--subtle))'}}>Tests run</span>
        </div>
        <div className="passed" style={{background:'var(--success-soft)',padding:'14px',borderRadius:'8px',border:'1px solid var(--success-line)',textAlign:'center'}}>
          <strong style={{fontSize:'24px',display:'block',color:'var(--success)'}}>{summary.passed}</strong>
          <span style={{fontSize:'13px',color:'var(--success)',fontWeight:600}}>Passed</span>
        </div>
        <div className={summary.failed?'failed':''} style={{background:summary.failed?'var(--danger-soft)':'var(--surface-raised, var(--surface-2))',padding:'14px',borderRadius:'8px',border:summary.failed?'1px solid var(--danger-line)':'1px solid var(--border,var(--border))',textAlign:'center'}}>
          <strong style={{fontSize:'24px',display:'block',color:summary.failed?'var(--danger)':'inherit'}}>{summary.failed}</strong>
          <span style={{fontSize:'13px',color:summary.failed?'var(--danger)':'var(--muted,var(--subtle))',fontWeight:summary.failed?600:400}}>Did not pass</span>
        </div>
        <div style={{background:'var(--surface-raised, var(--surface-2))',padding:'14px',borderRadius:'8px',border:'1px solid var(--border,var(--border))',textAlign:'center'}}>
          <strong style={{fontSize:'24px',display:'block'}}>{(summary.error||0)+(summary.not_run||0)+(summary.skipped||0)+(summary.xfailed||0)+(summary.xpassed||0)}</strong>
          <span style={{fontSize:'13px',color:'var(--muted,var(--subtle))'}}>Skipped or could not run</span>
        </div>
      </div>}
      {run.error&&<p className="error" role="alert">{run.error}</p>}
      {run.baseline_empty&&<p className="notice">No existing tests were collected. This run verifies only the approved generated cases.</p>}
      {run.suite_id&&<p className="provenance">{run.tests.filter(t=>t.origin==='existing').length} of the project’s own tests · {run.tests.filter(t=>t.origin==='generated').length} tests you approved</p>}
      <p className="muted">Several failing tests can share one cause, and code that no test reaches is not checked.</p>
      <div className="action-group"><button className="button secondary" onClick={()=>downloadText('tracefold-run-'+run.id+'.json',JSON.stringify({repo:profile.repo,source:profile.source,run},null,2),'application/json')}>Download full report</button>{run.suite_id?<a className="button secondary" href={'#execution/'+profile.id+'/generate/'+run.suite_id}>Check again after fixing →</a>:<a className="button secondary" href={'#execution/'+profile.id}>Back to the project’s tests →</a>}</div>
    </article>
    {run.suite_id&&<section className="surface delivery-export-card" style={{border:'1px solid var(--border)',margin:'16px 0'}}>
      <div className="section-heading">
        <div>
          <p className="eyebrow">Keep these tests</p>
          <h2>Add these tests to your project</h2>
        </div>
        {run.status==='passed'?<span className="badge">All tests passed</span>:<span className="badge">Fix the failures first, or keep them as a reminder</span>}
      </div>
      <p>
        Keep the approved tests with your code so they run on every future change.
      </p>

      {exportMessage&&<div className="notice" style={{marginTop:'12px',color:'var(--success)',background:'var(--success-soft)',padding:'12px 16px',borderRadius:'6px',display:'flex',justifyContent:'space-between',alignItems:'center'}}>
        <span>{exportMessage}</span>
        {prUrl&&<a className="button secondary" href={prUrl} target="_blank" rel="noreferrer" style={{fontWeight:700}}>Open PR on GitHub ↗</a>}
      </div>}
      {exportError&&<p className="error" role="alert" style={{marginTop:'12px'}}>{exportError}</p>}

      {showGhPrompt&&!prUrl&&<div style={{margin:'14px 0',padding:'14px',background:'var(--surface-raised, var(--surface-2))',borderRadius:'6px',border:'1px solid var(--border)'}}>
        <label htmlFor="gh-token-input" style={{display:'block',fontSize:'13px',fontWeight:600,marginBottom:'6px'}}>GitHub Personal Access Token (repo scope)</label>
        <div style={{display:'flex',gap:'8px',flexWrap:'wrap'}}>
          <input id="gh-token-input" type="password" placeholder="ghp_..." value={ghToken} onChange={e=>setGhToken(e.target.value)} style={{flex:1,minWidth:'220px'}}/>
          <button className="button" disabled={!!exporting||!ghToken.trim()} onClick={handlePushGitHub}>Submit & Open PR</button>
          <button className="button secondary" onClick={()=>setShowGhPrompt(false)}>Cancel</button>
        </div>
        <p className="field-help" style={{marginTop:'6px',fontSize:'12px',color:'var(--muted)'}}>Token is used only to create the branch and PR on {profile.repo}.</p>
      </div>}

      <div className="action-group" style={{marginTop:'16px',display:'flex',flexWrap:'wrap',gap:'8px'}}>
        {!profile.repo.startsWith('local/')&&<button className="button" disabled={!!exporting} onClick={handlePushGitHub}>
          {exporting==='github'?'Creating Pull Request…':'Open a pull request on GitHub'}
        </button>}
        <button className="button secondary" disabled={!!exporting} onClick={handleSaveLocal}>
          {exporting==='local'?'Saving…':'Save into the project folder'}
        </button>
        <button className="button secondary" disabled={!!exporting} onClick={handleDownloadCode}>
          {exporting==='download'?'Downloading…':'Download test files'}
        </button>
        <button className="button secondary" disabled={!!exporting} onClick={handleCopyCode}>
          {exporting==='copy'?'Copying…':'Copy test code'}
        </button>
      </div>
    </section>}
    {run.comparison&&<section className="surface comparison-panel"><div className="section-heading"><div><p className="eyebrow">Repair verification</p><h2>Same-suite comparison</h2></div><span className="badge">Unchanged approved tests</span></div><p>{run.comparison.complete?'Both executions completed':'Comparison includes an incomplete execution'} · {run.comparison.source_changed?'Source revision changed':'Same source revision'} · {run.comparison.same_environment?'Same environment':'Environment changed'}</p>
      {run.comparison.changes.length?<div className="comparison-list">{run.comparison.changes.map(c=><div key={c.id}><strong>{caseName(c.id)}</strong><span><StatusBadge status={c.before}/> → <StatusBadge status={c.after}/></span></div>)}</div>:<p>No generated case outcomes changed.</p>}
      <p>{run.comparison.added.length} generated cases added · {run.comparison.removed.length} removed{run.comparison.existing_inventory&&` · Existing inventory: ${run.comparison.existing_inventory.added.length} added / ${run.comparison.existing_inventory.removed.length} removed`}</p>
    </section>}
    {(()=>{
      const failures=run.tests.filter(t=>t.status==='failed'||t.status==='error')
      if(!failures.length)return null
      const triage=localTriage[run.id]||run.triage
      const counts=triage?{bug:triage.items.filter(i=>i.verdict==='code_bug').length,test:triage.items.filter(i=>i.verdict==='wrong_expectation').length,unclear:triage.items.filter(i=>i.verdict==='unclear').length}:null
      return <section className="surface failure-analysis">
        <div className="section-heading"><div><p className="eyebrow">What the failures mean</p><h2>{failures.length} failing test{failures.length>1?'s':''}</h2></div></div>
        {counts?<p><strong style={{color:'var(--danger)'}}>{counts.bug} likely bug{counts.bug===1?'':'s'} in the code</strong> · <strong style={{color:'var(--warning)'}}>{counts.test} likely wrong expectation{counts.test===1?'':'s'}</strong> · {counts.unclear} need your judgement. Each failure below carries its explanation. This is an AI assessment to guide you, not proof.</p>
          :<><p>A failing test means the code and the approved expectation disagree. Tracefold can explain each failure in plain language and say which side is more likely wrong.</p>
          <button className="button" disabled={!!triageJob} onClick={()=>{setTriageError('');void runJob<{items:FailureVerdict[]}>('executions/profiles/'+profile.id+'/runs/'+run.id+'/triage',{},setTriageJob as (j:Job)=>void)
            .then(result=>setLocalTriage(v=>({...v,[run.id]:result}))).catch(e=>setTriageError(e instanceof Error?e.message:String(e))).finally(()=>setTriageJob(undefined))}}>Explain the failures</button></>}
        <JobProgress job={triageJob}/>
        <ErrorNotice message={triageError}/>
      </section>})()}
    <section className="surface"><div className="section-heading"><div><p className="eyebrow">Per-test evidence</p><h2>Test results</h2></div><label className="compact-label">Show cases<select aria-label="Filter test results" value={filter} onChange={e=>setFilter(e.target.value)}><option value="all">All cases ({run.tests.length})</option><option value="attention">Needs review ({attention.length})</option><option value="passed">Passed ({run.tests.length-attention.length})</option></select></label></div>
      <label htmlFor="case-search">Find a test</label><input id="case-search" type="search" value={search} onChange={e=>setSearch(e.target.value)} placeholder="Search case name or file path"/><p className="field-help" role="status">Showing {visible.length} of {filtered.length} matching cases</p>
      {!visible.length&&<p className="empty-state">No cases match this filter. Choose All cases to view the execution inventory.</p>}
      {visible.map(test=><details className="test-result" key={test.id} open={test.status!=='passed'}><summary><StatusBadge status={test.status}/><strong>{caseName(test.id)}</strong><span className="case-origin">{test.origin==='generated'?'your approved test':'project’s own test'}</span></summary>{test.status!=='passed'&&<p className="short-reason">{shortReason(test.detail)}</p>}{(()=>{const v=(localTriage[run.id]||run.triage)?.items.find(i=>test.id.endsWith('::'+i.test)&&(!i.path||test.id.includes(i.path)));return v?<VerdictNote verdict={v}/>:null})()}<details className="tech-details"><summary>Technical details</summary><p className="location">{test.id} · {test.seconds??0}s</p><pre>{test.detail||'Assertions completed.'}</pre></details></details>)}
      {visible.length<filtered.length&&<button className="button secondary" onClick={()=>setLimit(v=>v+50)}>Show more test cases</button>}
    </section>
    {profile.runs.length>1&&<section className="surface"><label htmlFor="saved-run-picker">Show another run</label><select id="saved-run-picker" value={run.id} onChange={e=>showRun(profile.id,e.target.value)}>{[...profile.runs].reverse().map(r=><option key={r.id} value={r.id}>{timeLabel(r.completed_at)} · {statusText(r.status)} · {r.suite_id?'Existing + generated':'Existing tests'} · {r.id.slice(0,8)}</option>)}</select></section>}
    <details className="surface execution-diagnostics"><summary>Execution details and native artifacts</summary><p className="hash">Source {profile.source.revision}</p><p className="hash">Profile {run.profile_hash}</p><p className="hash">Environment {run.environment_id}</p>{run.suite_hash&&<p className="hash">Approved suite SHA256 {run.suite_hash}</p>}<p>{run.environment_id===profile.environment?.id?'Matches the prepared environment':'A different environment is now prepared; this report retains its original identity.'}</p>
      <details><summary>Effective test configuration</summary><pre>{JSON.stringify(run.effective_config,null,2)}</pre></details>
      {!!run.collection_errors?.length&&<details open><summary>Collection errors</summary><pre>{JSON.stringify(run.collection_errors,null,2)}</pre></details>}
      {!!run.collection_skips?.length&&<details><summary>Collection skips</summary><pre>{JSON.stringify(run.collection_skips,null,2)}</pre></details>}
      <details><summary>Execution output</summary><pre>{run.log||'No additional output.'}</pre></details>
      {run.artifacts?.map(a=><details key={a.name}><summary>{a.name} · {a.media_type}</summary><p className="hash">SHA256 {a.sha256}</p><pre>{a.content}</pre></details>)}
    </details>
  </section>
}
