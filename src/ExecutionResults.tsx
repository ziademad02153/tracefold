import {RuleResults} from './RuleResults'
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
  const errors=lines.filter(l=>l.startsWith('E ')).map(l=>l.slice(2).trim())
  const main=errors.find(l=>!l.startsWith('+')&&!l.startsWith('-')&&!l.startsWith('?'))||errors.at(-1)
  return (main||lines.at(-1)||'No details were recorded.').slice(0,220)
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
  const [suiteFiles,setSuiteFiles]=useState<{files:{path:string;content:string}[];scenarios:Record<string,string>;verdicts:FailureVerdict[]}>()
  const [copied,setCopied]=useState('')
  const [manualCopy,setManualCopy]=useState('')
  const [recheck,setRecheck]=useState('')
  const [recheckError,setRecheckError]=useState('')
  useEffect(()=>{
    if(!run?.suite_id){setSuiteFiles(undefined);return}
    // Assessments made while the draft was checked against the same code are shown straight away.
    api<{files:{path:string;content:string}[];metadata:{scenarios?:{name:string;description:string}[];self_check?:{path:string;preview:Record<string,{verdict?:FailureVerdict['verdict'];confidence?:FailureVerdict['confidence'];explanation?:string}>}[]}}>('executions/suites/'+run.suite_id)
      .then(sx=>setSuiteFiles({files:sx.files,scenarios:Object.fromEntries((sx.metadata.scenarios||[]).map(x=>[x.name,x.description])),
        verdicts:(sx.metadata.self_check||[]).flatMap(c=>Object.entries(c.preview||{}).filter(([,v])=>v.verdict).map(([test,v])=>({test,path:c.path,verdict:v.verdict!,confidence:v.confidence||'low',explanation:v.explanation||''})))}))
      .catch(()=>setSuiteFiles(undefined))
  },[run?.suite_id])
  function testSource(id:string){
    const [path,name]=[id.split('::')[0],id.split('::').pop()||'']
    const file=suiteFiles?.files.find(f=>path.endsWith(f.path)||f.path.endsWith(path))
    if(!file)return ''
    const lines=file.content.split('\n')
    if(!file.path.endsWith('.py')){
      // C/C++: a Unity function `void test_x(void) {` or a GoogleTest `TEST(Suite, x) {`, up to its closing brace.
      const esc=(t:string)=>t.replace(/[.*+?^${}()|[\]\\]/g,'\\$&')
      const [suiteName,caseName]=name.includes('.')?name.split('.',2):['[^,]+',name]
      const head=new RegExp('^\\s*(?:void\\s+'+esc(name)+'\\s*\\(|TEST(?:_F|_P)?\\s*\\(\\s*'+(name.includes('.')?esc(suiteName):suiteName)+'\\s*,\\s*'+esc(caseName)+'\\s*\\))')
      const first=lines.findIndex(l=>head.test(l))
      if(first<0)return ''
      let depth=0,seen=false,last=first
      for(let i=first;i<lines.length;i++){for(const c of lines[i]){if(c==='{'){depth++;seen=true}else if(c==='}')depth--}last=i;if(seen&&depth<=0)break}
      return lines.slice(first,last+1).join('\n')
    }
    const start=lines.findIndex(l=>l.startsWith('def '+name+'(')||l.startsWith('async def '+name+'('))
    if(start<0)return ''
    let end=start+1;while(end<lines.length&&(lines[end].startsWith(' ')||lines[end].startsWith('\t')||!lines[end].trim()))end++
    const imports=lines.filter(l=>/^(from|import) /.test(l)).join('\n')
    return imports+'\n\n'+lines.slice(start,end).join('\n').trimEnd()
  }
  function fixRequest(test:{id:string;detail:string},verdict?:FailureVerdict){
    const name=test.id.split('::').pop()||test.id
    const expected=suiteFiles?.scenarios[name]||name.replace(/^test_?\d*_?/,'').replaceAll('_',' ')
    const source=testSource(test.id)
    return [`An automated test of my project "${profile.repo.replace(/^local\//,'')}" fails.`,'',
      `Expected behaviour: ${expected}`,`What happened: ${shortReason(test.detail)}`,
      verdict?`Independent assessment: ${verdict.verdict==='code_bug'?'likely a bug in the code':verdict.verdict==='wrong_expectation'?'likely a wrong test expectation':'unclear'} — ${verdict.explanation}`:'',
      '',source?'The test:\n```'+(test.id.split('::')[0].endsWith('.py')?'python':test.id.split('::')[0].endsWith('.c')?'c':'cpp')+'\n'+source+'\n```':'','',
      'Full error output:\n```\n'+(test.detail||'').slice(-3000)+'\n```','',
      'Please fix the product code so this behaviour works, without changing the test. If the expected behaviour itself is wrong for this project, explain why instead of changing code.'].filter((l,i,a)=>l!==''||a[i-1]!=='').join('\n')
  }
  function reportHtml(){
    if(!run)return ''
    const esc=(t:string)=>t.replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c] as string))
    const triage=localTriage[run.id]||run.triage
    const label=(id:string)=>{const n=id.split('::').pop()||id;return suiteFiles?.scenarios[n]||n.replace(/^test_?\d*_?/,'').replaceAll('_',' ')}
    const failing=run.tests.filter(t=>t.status==='failed'||t.status==='error')
    const passing=run.tests.filter(t=>t.status==='passed')
    const verdictText=(v?:FailureVerdict)=>!v?'':v.verdict==='code_bug'?'Likely a bug in the code':v.verdict==='wrong_expectation'?'Likely a wrong test expectation':'Needs judgement'
    const rows=failing.map(t=>{const v=triage?.items.find(i=>t.id.endsWith('::'+i.test));return `<li class="bad"><b>${esc(label(t.id))}</b><div class="why">${esc(shortReason(t.detail))}</div>${v?`<div class="ai"><b>${verdictText(v)}.</b> ${esc(v.explanation)}</div>`:''}</li>`}).join('')
    const ok=passing.map(t=>`<li>${esc(label(t.id))}</li>`).join('')
    return `<!doctype html><html><head><meta charset="utf-8"><title>Tracefold report</title><style>
body{font-family:Inter,Segoe UI,system-ui,sans-serif;max-width:860px;margin:40px auto;padding:0 24px;color:#111827}
h1{font-size:28px;margin:0}.meta{color:#6b7280;margin:6px 0 24px}.cards{display:flex;gap:12px;margin:16px 0 28px}
.card{flex:1;border:1px solid #e5e7eb;border-radius:12px;padding:14px}.card b{display:block;font-size:26px}.good{color:#15803d}.badc{color:#b91c1c}
h2{font-size:18px;margin-top:28px;border-bottom:2px solid #00aeef;padding-bottom:6px}ul{padding:0;list-style:none}li{border:1px solid #e5e7eb;border-radius:10px;padding:10px 14px;margin:8px 0}
li.bad{border-left:4px solid #b91c1c}.why{font-family:Consolas,monospace;font-size:13px;color:#7f1d1d;margin-top:4px}.ai{font-size:14px;color:#374151;margin-top:6px}
.foot{color:#9ca3af;font-size:12px;margin-top:32px}@media print{li{break-inside:avoid}}</style></head><body>
<h1>Test report: ${esc(profile.repo.replace(/^local\//,''))}</h1><div class="meta">${esc(timeLabel(run.completed_at))} · generated by Tracefold</div>
<div class="cards"><div class="card"><b>${run.tests.length}</b>behaviours tested</div><div class="card"><b class="good">${passing.length}</b>work</div><div class="card"><b class="badc">${failing.length}</b>do not work</div>${run.coverage?`<div class="card"><b>${run.coverage.percent_covered_display}%</b>of the code reached</div>`:''}</div>
${failing.length?`<h2>Problems to fix (${failing.length})</h2><ul>${rows}</ul>`:'<h2>No problems found</h2>'}
<h2>Working behaviours (${passing.length})</h2><ul>${ok}</ul>
<div class="foot">AI assessments are advice to help you decide; the pass/fail results come from actually running the tests.</div></body></html>`
  }
  async function copyText(key:string,text:string){
    try{await navigator.clipboard.writeText(text);setCopied(key);setTimeout(()=>setCopied(''),2500)}
    catch{setManualCopy(text)}  // clipboard blocked: show the text so it can be copied by hand
  }
  async function checkAgain(){
    if(!run?.suite_id)return
    setRecheckError('')
    try{
      setRecheck('Reading your current project files…')
      const fresh=await api<ExecutionProfile>('executions/profiles/'+profile.id+'/revision',{profile_hash:profile.profile_hash,ref:profile.requested_ref||'local'})
      setRecheck('Preparing the environment (usually reused, so this is quick)…')
      const ready=await api<ExecutionProfile>('executions/profiles/'+fresh.id+'/prepare',{profile_hash:fresh.profile_hash})
      if(!ready.environment)throw new Error(ready.error||'The environment could not be prepared.')
      setRecheck('Running the same approved tests on your current files…')
      const sx=await api<{suite_hash:string}>('executions/suites/'+run.suite_id)
      const done=await api<ExecutionProfile>('executions/profiles/'+fresh.id+'/runs',{profile_hash:ready.profile_hash,suite_id:run.suite_id,suite_hash:sx.suite_hash})
      const latest=done.runs.at(-1)
      if(latest)location.hash='#execution/'+done.id+'/'+latest.id
    }catch(e){setRecheckError(e instanceof Error?e.message:String(e))}
    finally{setRecheck('')}
  }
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
        <p className="eyebrow">Results</p>
        <h2>{runId ? 'This result was not found' : 'No results yet'}</h2>
      </div>
    </div>
    <p>
      {runId ? 'It belongs to a different test setup. Open the project to see its latest results.' : 'Generate tests or run the project’s own tests above. Results appear here when they finish.'}
    </p>
    <div className="action-group" style={{marginTop:'16px'}}>
      {runId&&<a className="button secondary" href={'#project/'+encodeURIComponent(profile.repo)}>Back to the project</a>}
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
      {run.baseline_empty&&<p className="notice">This project has no tests of its own yet, so only the tests you approved ran.</p>}
      {run.suite_id&&<p className="provenance">{run.tests.filter(t=>t.origin==='existing').length} of the project’s own tests · {run.tests.filter(t=>t.origin==='generated').length} tests you approved</p>}
      <p className="muted">Several failing tests can share one cause, and code that no test reaches is not checked.</p>
      {recheck&&<p className="progress" role="status">{recheck}</p>}<ErrorNotice message={recheckError}/>
      <div className="action-group"><button className="button secondary" onClick={()=>downloadText('Tracefold report - '+profile.repo.replace(/^local\//,'').replaceAll('/','-')+'.html',reportHtml(),'text/html')}>Download report</button>{run.suite_id?<button className="button primary-cta" disabled={!!recheck} onClick={()=>void checkAgain()}>{recheck?'Checking…':'Check again after fixing'}</button>:<a className="button secondary" href={'#execution/'+profile.id}>Back to the project’s tests →</a>}</div>
    </article>
    {run.comparison&&(()=>{
      const c=run.comparison
      const fixed=c.changes.filter(x=>x.before!=='passed'&&x.after==='passed')
      const broke=c.changes.filter(x=>x.before==='passed'&&x.after!=='passed')
      const still=run.tests.filter(t=>t.origin==='generated'&&t.status!=='passed').filter(t=>!broke.some(b=>b.id===t.id))
      const label=(id:string)=>{const n=id.split('::').pop()||id;return suiteFiles?.scenarios[n]||n.replace(/^test_?\d*_?/,'').replaceAll('_',' ')}
      return <section className="surface comparison-panel">
        <div className="section-heading"><div><p className="eyebrow">Since the last check</p><h2>{fixed.length?`${fixed.length} fixed`:'Nothing newly fixed'}{broke.length?` · ${broke.length} newly broken`:''}</h2></div></div>
        {!c.source_changed&&<p className="notice">The project files did not change since the last check, so the results are expected to be the same.</p>}
        {fixed.length>0&&<><h3 className="compare-title good">Fixed ✓</h3><ul className="compare-list">{fixed.map(x=><li key={x.id}>{label(x.id)}</li>)}</ul></>}
        {broke.length>0&&<><h3 className="compare-title bad">Newly broken: these worked before</h3><ul className="compare-list bad">{broke.map(x=><li key={x.id}>{label(x.id)}</li>)}</ul></>}
        {still.length>0&&<><h3 className="compare-title">Still not working</h3><ul className="compare-list">{still.map(t=><li key={t.id}>{label(t.id)}</li>)}</ul></>}
        {!c.same_environment&&<p className="field-help">The test environment was rebuilt between the two checks.</p>}
      </section>})()}
    {(()=>{
      const failures=run.tests.filter(t=>t.status==='failed'||t.status==='error')
      if(!failures.length)return null
      const triage=localTriage[run.id]||run.triage||(suiteFiles?.verdicts.length?{items:suiteFiles.verdicts}:undefined)
      const counts=triage?{bug:triage.items.filter(i=>i.verdict==='code_bug').length,test:triage.items.filter(i=>i.verdict==='wrong_expectation').length,unclear:triage.items.filter(i=>i.verdict==='unclear').length}:null
      return <section className="surface failure-analysis">
        <div className="section-heading"><div><p className="eyebrow">Problems found</p><h2>{failures.length} thing{failures.length>1?'s':''} to fix</h2></div></div>
        {counts?<p><strong style={{color:'var(--danger)'}}>{counts.bug} likely bug{counts.bug===1?'':'s'} in the code</strong> · <strong style={{color:'var(--warning)'}}>{counts.test} likely wrong expectation{counts.test===1?'':'s'}</strong> · {counts.unclear} need your judgement. Each failure below carries its explanation. This is an AI assessment to guide you, not proof.</p>
          :<><p>A failing test means the code and the approved expectation disagree. Tracefold can explain each failure in plain language and say which side is more likely wrong.</p>
          <button className="button" disabled={!!triageJob} onClick={()=>{setTriageError('');void runJob<{items:FailureVerdict[]}>('executions/profiles/'+profile.id+'/runs/'+run.id+'/triage',{},setTriageJob as (j:Job)=>void)
            .then(result=>setLocalTriage(v=>({...v,[run.id]:result}))).catch(e=>setTriageError(e instanceof Error?e.message:String(e))).finally(()=>setTriageJob(undefined))}}>Explain the failures</button></>}
        <JobProgress job={triageJob}/>
        <ErrorNotice message={triageError}/>
        <ol className="problem-list">{failures.map(test=>{
          const v=triage?.items.find(i=>test.id.endsWith('::'+i.test)&&(!i.path||test.id.includes(i.path)))
          const name=test.id.split('::').pop()||test.id
          return <li key={test.id} className={'problem '+(v?.verdict||'')}>
            <div className="problem-head"><strong>{suiteFiles?.scenarios[name]||name.replace(/^test_?\d*_?/,'').replaceAll('_',' ')}</strong>
              <button className="button secondary" style={{padding:'6px 14px',fontSize:'13px'}} onClick={()=>void copyText(test.id,fixRequest(test,v))}>{copied===test.id?'Copied ✓':'Copy fix request'}</button></div>
            <p className="short-reason">{shortReason(test.detail)}</p>
            {v&&<VerdictNote verdict={v}/>}
          </li>})}</ol>
        <div className="action-group" style={{marginTop:'10px'}}>
          <button className="button secondary" onClick={()=>void copyText('all',failures.map(t=>fixRequest(t,triage?.items.find(i=>t.id.endsWith('::'+i.test)))).join('\n\n---\n\n'))}>{copied==='all'?'Copied ✓':'Copy all fix requests'}</button>
        </div>
        {manualCopy&&<div className="manual-copy"><p><strong>Copy this text</strong> (it is already selected; press Ctrl+C), then paste it into your AI coding assistant.</p>
          <textarea readOnly rows={12} value={manualCopy} ref={el=>{el?.focus();el?.select()}}/>
          <button className="button secondary" onClick={()=>setManualCopy('')}>Close</button></div>}
        <p className="field-help">Paste a fix request into your AI coding assistant. After the code is fixed, click “Check again after fixing”.</p>
      </section>})()}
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
    {profile.provider_id==='c-host'&&<RuleResults repo={profile.repo}/>}
    {(()=>{const ub=run.findings?.undefined_behaviour||[];const sa=(run.findings?.static_analysis||[]).filter(f=>f.severity!=='style'&&f.severity!=='information');if(!ub.length&&!sa.length)return null
      return <section className="surface"><div className="section-heading"><div><p className="eyebrow">Found while checking</p><h2>Risky code to look at</h2></div></div>
        <p className="field-help">These are not failed tests. They are places where the code did something unsafe while running, or patterns a code checker flagged without running it. Each one is worth a look by the engineer who owns the file.</p>
        {!!ub.length&&<><h3>Unsafe behaviour seen while the tests ran ({ub.length})</h3><ul className="finding-list">{ub.slice(0,30).map((f,i)=><li key={i}><strong>{caseName(f.test)}</strong> · {f.message}</li>)}</ul></>}
        {!!sa.length&&<><h3>Flagged by the code checker ({sa.length})</h3><ul className="finding-list">{sa.slice(0,30).map((f,i)=><li key={i}><span className="location">{f.path}:{f.line}</span> · {f.message} <span className="case-origin">{f.severity}</span></li>)}</ul></>}
      </section>})()}
    <section className="surface"><div className="section-heading"><div><p className="eyebrow">Every test</p><h2>All test results</h2></div><label className="compact-label">Show cases<select aria-label="Filter test results" value={filter} onChange={e=>setFilter(e.target.value)}><option value="all">All cases ({run.tests.length})</option><option value="attention">Needs review ({attention.length})</option><option value="passed">Passed ({run.tests.length-attention.length})</option></select></label></div>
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
