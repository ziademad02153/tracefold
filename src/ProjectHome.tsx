import {ErrorNotice} from './ErrorNotice'
import {useEffect,useState} from 'react'
import {api} from './api'
import type {ExecutionActivity,ExecutionProfile} from './executionTypes'
import {StatusBadge,statusText,timeLabel,showRun} from './executionUi'
import {ProjectActions} from './ProjectActions'
import {ModelSelector} from './ModelSelector'
import {VirtualBoard} from './VirtualBoard'
import {JobProgress} from './JobProgress'
import {runJob,waitForJob,type Job} from './jobs'

export type ProjectRun={id:string;session_id:string;status:string;completed_at:string;sha:string;summary?:{total:number;passed:number;failed:number;blocked:number;skipped:number;not_run:number}|null}
export type ProjectSummary={repo:string;suite_count:number;test_count:number;run_count:number;latest_run:ProjectRun|null;suites:{id:string;function:string;path:string;test_count:number;created_at:string}[];runs:ProjectRun[]}

export function ProjectNavigation({repo,active,language}:{repo:string;active:'overview'|'tests'|'runs'|'ai-review'|'requirements';language?:string}){
  const encoded=encodeURIComponent(repo)
  const local=repo.startsWith('local/')
  const name=local?repo.slice(6):repo.split('/').pop()||repo
  return <div className="project-header">
    <p className="eyebrow breadcrumb"><a href="#projects">Projects</a> / {name}</p>
    <div className="project-title-row">
      <div><h2 className="project-title">{name}</h2>
        <p className="project-meta">{local?'Folder on this computer':<>GitHub · {repo.split('/')[0]}</>}{language?' · '+language:''}</p></div>
      <ProjectActions repo={repo}/>
    </div>
    <nav className="project-tabs" aria-label="Project navigation">{([['overview','Overview','project'],['requirements','System file','requirements'],['runs','Run history','runs'],['ai-review','Pull request review','ai-review']] as const).filter(([key])=>!(local&&key==='ai-review')).map(([key,label,route])=><a key={key} href={'#'+route+'/'+encoded} aria-current={active===key?'page':undefined}>{label}</a>)}</nav>
  </div>
}

type ModuleTarget={id:string;label:string;description:string}

type Found={source:any;provider_id:string;discovery:any;accepted?:number}

export function ProjectHome({repo}:{repo:string}){
  const [activity,setActivity]=useState<ExecutionActivity>()
  const [profiles,setProfiles]=useState<ExecutionProfile[]>([])
  const [profile,setProfile]=useState<ExecutionProfile>()
  const [targets,setTargets]=useState<ModuleTarget[]>([])
  const [loading,setLoading]=useState(true)
  const [actionBusy,setActionBusy]=useState('')
  const [actionMessage,setActionMessage]=useState('')
  const [actionError,setActionError]=useState('')
  const [ghToken,setGhToken]=useState('')
  const [showGhPrompt,setShowGhPrompt]=useState(false)
  const [prUrl,setPrUrl]=useState('')
  const [version,setVersion]=useState(0)
  const [drafts,setDrafts]=useState<{id:string;origin_profile_id:string}[]>([])
  const [descriptions,setDescriptions]=useState<Record<string,string>>({})
  const [depth,setDepth]=useState<'quick'|'thorough'>()
  const [job,setJob]=useState<Job>()
  const [found,setFound]=useState<Found>()

  useEffect(()=>{
    let active=true;setLoading(true);setActionError('')
    async function load(){
      try{
        const [actRes,profRes]=await Promise.allSettled([
          api<ExecutionActivity[]>('executions/activity?repo='+encodeURIComponent(repo)),
          api<ExecutionProfile[]>('executions/profiles?repo='+encodeURIComponent(repo))
        ])
        if(!active)return
        if(actRes.status==='fulfilled'&&actRes.value.length)setActivity(actRes.value[0])
        api<Job<ExecutionProfile&{draft_suite_id?:string}>[]>('executions/jobs?repo='+encodeURIComponent(repo)).then(list=>{
          const running=list.find(item=>item.kind==='pipeline')
          if(active&&running&&!job)void followPipeline(running)
        }).catch(()=>null)
        api<{id:string;state:string;origin_profile_id:string;metadata?:{scenarios?:{name:string;description:string}[]}}[]>('executions/suites?repo='+encodeURIComponent(repo))
          .then(list=>{if(!active)return;setDrafts(list.filter(item=>item.state==='draft'))
            setDescriptions(Object.fromEntries(list.flatMap(item=>(item.metadata?.scenarios||[]).map(sc=>[sc.name,sc.description]))))}).catch(()=>null)
        if(profRes.status==='fulfilled'&&profRes.value.length){
          const list=profRes.value
          setProfiles([...list].reverse())
          const activeProf=list.find(p=>p.runs.length>0)||list[list.length-1]
          setProfile(activeProf)
          if(activeProf){
            api<{targets:ModuleTarget[]}>('executions/profiles/'+activeProf.id+'/generation-context').then(ctx=>{
              if(active&&ctx.targets)setTargets(ctx.targets)
            }).catch(()=>null)
          }
        }
      }catch(f){if(active)setActionError(f instanceof Error?f.message:String(f))}
      finally{if(active)setLoading(false)}
    }
    void load();return()=>{active=false}
  },[repo,version])

  // The demo launcher asks for an automatic start, so a first-time user sees the whole journey without extra clicks.
  useEffect(()=>{
    if(loading)return
    let requested=null
    try{requested=sessionStorage.getItem('tracefold:autostart')}catch{/* unavailable */}
    if(requested!==repo)return
    try{sessionStorage.removeItem('tracefold:autostart')}catch{/* unavailable */}
    if(!profile&&!job&&!drafts.length)void handleAutoPipeline()
  },[loading,repo])

  const encoded=encodeURIComponent(repo)
  const latestRun=profile?.runs.at(-1)
  const firmware=profile?.provider_id==='c-host'
  const latestSummary=latestRun?.summary
  const totalVerified=latestSummary?.passed??(activity?.latest_run?.summary?.passed??0)
  const hasFailures=Boolean(latestSummary?.failed&&latestSummary.failed>0)
  const passRate=latestSummary?.total?Math.round((latestSummary.passed/latestSummary.total)*100):(latestRun?.status==='passed'?100:0)

  const chosenDepth:'quick'|'thorough'=depth??(targets.length>10?'quick':'thorough')
  const estimate=targets.length?(chosenDepth==='quick'?`about ${Math.max(1,Math.round(targets.length*1))} minute${targets.length>1?'s':''}`:`about ${targets.length*2}–${targets.length*4} minutes`):''

  // Before the first test: say what kind of project was found, and ask firmware projects for their system file.
  async function start(){
    setActionError('');setActionMessage('')
    try{
      setActionBusy('Looking at the project…')
      const ref=repo.startsWith('local/')?'local':'main'
      const [disc,docs]=await Promise.all([api<Found>('executions/discover',{repo,ref,provider_id:'auto',component:'.'},'POST'),
        api<{rules:{status:string}[]}[]>('requirements?repo='+encodeURIComponent(repo)).catch(()=>[])])
      const accepted=docs.reduce((n,d)=>n+d.rules.filter(r=>r.status==='accepted').length,0)
      if(profile&&profile.provider_id===disc.provider_id&&(disc.provider_id!=='c-host'||accepted)){setActionBusy('');void handleAutoPipeline(disc);return}
      setFound({...disc,accepted})
    }catch(e){setActionError(e instanceof Error?e.message:String(e))}finally{setActionBusy('')}
  }

  async function changeKind(kind:string){
    setActionBusy('Reading the project again…');setActionError('')
    try{setFound({...await api<Found>('executions/discover',{repo,ref:repo.startsWith('local/')?'local':'main',provider_id:kind,component:'.'},'POST'),accepted:found?.accepted||0})}
    catch(e){setActionError(e instanceof Error?e.message:String(e))}finally{setActionBusy('')}
  }

  async function handleAutoPipeline(known?:Found){
    setFound(undefined)
    setActionError('');setActionMessage('')
    try{
      // A folder on this computer changes as people edit it: always test its current files.
      let activeProf=repo.startsWith('local/')?undefined:profile
      if(!activeProf){
        setActionBusy('Step 1 of 3 · Reading the project and detecting its language and setup…')
        const targetRef = repo.startsWith('local/') ? 'local' : 'main'
        const disc=known||await api<Found>('executions/discover',{repo,ref:targetRef,provider_id:'auto',component:'.'},'POST')
        const defaultCfg = disc.discovery?.recommended_config || {
          component_root:'.',
          runtime:disc.discovery?.recommended_runtime||'3.11',
          requirements_files:disc.discovery?.requirements_files||[],
          pythonpath:['.'],
          install_project:false,
          extras:[]
        }
        activeProf=await api<ExecutionProfile>('executions/profiles',{repo,requested_ref:targetRef,ref:targetRef,provider_id:disc.provider_id,config:defaultCfg},'POST')
        setProfile(activeProf)
      }
      setActionBusy(activeProf.environment
        ?'Step 2 of 3 · Generating draft tests module by module with the company model. Large projects can take several minutes…'
        :activeProf.provider_id==='c-host'?'Step 2 of 3 · Checking that each firmware file builds with fake hardware, then generating draft tests. This can take several minutes…'
        :'Step 2 of 3 · Installing dependencies into an isolated environment, then generating draft tests. This can take several minutes…')
      setActionBusy('')
      const updated=await runJob<ExecutionProfile&{draft_suite_id?:string}>('executions/profiles/'+activeProf.id+'/auto-pipeline',{profile_hash:activeProf.profile_hash,depth:chosenDepth},setJob as (j:Job)=>void)
      finishPipeline(updated)
    }catch(e){setActionError(e instanceof Error?e.message:String(e))}
    finally{setActionBusy('');setJob(undefined);setVersion(v=>v+1)}
  }

  function finishPipeline(updated:ExecutionProfile&{draft_suite_id?:string}){
    setProfile(updated)
    if(updated.draft_suite_id){location.hash='#execution/'+updated.id+'/generate/'+updated.draft_suite_id;return}
    if(updated.error)setActionError(updated.error)
    else setActionMessage('Environment ready. No modules are eligible for generation; run the existing tests from Environment & runs.')
  }

  async function followPipeline(running:Job<ExecutionProfile&{draft_suite_id?:string}>){
    try{finishPipeline(await waitForJob(running,setJob as (j:Job)=>void))}
    catch(e){setActionError(e instanceof Error?e.message:String(e))}
    finally{setJob(undefined);setVersion(v=>v+1)}
  }

  async function handleExportLocal(){
    if(!latestRun?.suite_id)return
    setActionBusy('Exporting test suite to local repository…')
    setActionError('');setActionMessage('')
    try{
      const res=await api<{success:boolean;target_dir:string;message:string}>('executions/suites/'+latestRun.suite_id+'/export-local',{},'POST')
      setActionMessage(res.message||('Saved to '+res.target_dir))
    }catch(e){setActionError(e instanceof Error?e.message:String(e))}
    finally{setActionBusy('')}
  }

  async function handlePushGitHub(){
    if(!latestRun?.suite_id)return
    setActionBusy('Pushing to GitHub branch and opening Pull Request…')
    setActionError('');setActionMessage('')
    try{
      const res=await api<{success:boolean;pr_url:string;pr_number:number;message:string}>('executions/suites/'+latestRun.suite_id+'/export-github',{token:ghToken.trim()||undefined},'POST')
      if(res.pr_url){
        setPrUrl(res.pr_url)
        setActionMessage(res.message||'Pull request opened successfully on GitHub!')
        setShowGhPrompt(false)
      }
    }catch(e){
      const msg=e instanceof Error?e.message:String(e)
      if(msg.includes('token')||msg.includes('Token'))setShowGhPrompt(true)
      setActionError(msg)
    }finally{setActionBusy('')}
  }

  return <div className="project-home">

    <ProjectNavigation repo={repo} active="overview" language={profile?(firmware?'C / C++ firmware':'Python'):undefined}/>

    {loading&&<p role="status">Loading project…</p>}
    {actionBusy&&<p className="progress" role="status">{actionBusy}</p>}
    <JobProgress job={job}/>
    {actionMessage&&<div className="notice" style={{color:'var(--success)',background:'var(--success-soft)',padding:'12px 16px',borderRadius:'6px',margin:'14px 0',display:'flex',justifyContent:'space-between',alignItems:'center'}}>
      <span>{actionMessage}</span>
      {prUrl&&<a className="button secondary" href={prUrl} target="_blank" rel="noreferrer" style={{fontWeight:700}}>Open PR on GitHub ↗</a>}
    </div>}
    <ErrorNotice message={actionError}/>

    {showGhPrompt&&!prUrl&&<div className="surface" style={{margin:'14px 0',padding:'14px',border:'1px solid var(--border)'}}>
      <label htmlFor="overview-gh-token" style={{display:'block',fontSize:'13px',fontWeight:600,marginBottom:'6px'}}>GitHub Personal Access Token (repo scope)</label>
      <div style={{display:'flex',gap:'8px',flexWrap:'wrap'}}>
        <input id="overview-gh-token" type="password" placeholder="ghp_..." value={ghToken} onChange={e=>setGhToken(e.target.value)} style={{flex:1,minWidth:'220px'}}/>
        <button className="button" disabled={!!actionBusy||!ghToken.trim()} onClick={handlePushGitHub}>Submit & Open PR</button>
        <button className="button secondary" onClick={()=>setShowGhPrompt(false)}>Cancel</button>
      </div>
      <p className="field-help" style={{marginTop:'6px',fontSize:'12px',color:'var(--muted)'}}>Token is used only to create the branch and PR on {repo}.</p>
    </div>}

    <section className="surface action-card">
      <div className="section-heading">
        <div>
          <p className="eyebrow">Test this project</p>
          <h2 style={{margin:0}}>{drafts.length>0?'Your draft tests are ready to review':latestRun?'Run your tests again or add more':'Find out what works and what is broken'}</h2>
        </div>
      </div>
      <ol className="step-list">
        <li><strong>Generate</strong>Tracefold reads your code and writes tests for it.</li>
        <li><strong>Review</strong>Each test appears as one sentence. Keep it, remove it or correct it.</li>
        <li><strong>Run</strong>See which behaviours fail and why, in plain language.</li>
      </ol>
      {drafts.length>0&&<div className="notice" style={{display:'flex',justifyContent:'space-between',alignItems:'center',gap:'12px',flexWrap:'wrap',marginBottom:'14px'}}>
        <span><strong>Your latest draft is waiting for your review.</strong> Nothing runs until you approve it.</span>
        <a className="button primary-cta" href={'#execution/'+drafts[drafts.length-1].origin_profile_id+'/generate/'+drafts[drafts.length-1].id}>Review now →</a>
      </div>}
      <div className="action-group" style={{display:'flex',flexWrap:'wrap',gap:'10px',alignItems:'center'}}>
        <fieldset className="depth-choice" disabled={!!actionBusy||!!job}>
          <legend className="depth-legend">How deep should Tracefold check?</legend>
          <label className={chosenDepth==='quick'?'selected':''}><input type="radio" name="depth" checked={chosenDepth==='quick'} onChange={()=>setDepth('quick')}/><strong>Quick</strong><span>~1 min per file · good for a first look</span></label>
          <label className={chosenDepth==='thorough'?'selected':''}><input type="radio" name="depth" checked={chosenDepth==='thorough'} onChange={()=>setDepth('thorough')}/><strong>Thorough</strong><span>~2–4 min per file · also tests the parts a quick check misses</span></label>
        </fieldset>
        <div className="test-types" aria-label="Types of testing included">
          <span className="test-types-title">Included:</span>
          {(!profile?[['Unit','each function on its own'],['Boundary / Edge cases','values exactly at the limits'],['Fault injection','simulated failures: lost sensor, timeouts, error codes'],
            ['Regression','the same tests re-check every change'],['Mutation','Protection score: planted mistakes the tests must catch']]
           :firmware?[['Unit','each firmware function on its own'],['Hardware fakes','every HAL/driver call is faked and checked'],['Registers','register values set and read by the tests'],
            ['Interrupts','interrupt handlers called directly'],['Boundary / Edge cases','values exactly at the limits'],['Fault injection','failed sensors, timeouts and error codes from the hardware'],
            ['Memory safety','buffer overruns, use after free, undefined behaviour'],['Regression','the same tests re-check every change'],['Mutation','Protection score: planted mistakes the tests must catch']]
           :[['Unit','each function on its own'],['Integration','parts working together'],['API','requests and responses (web/API projects)'],
            ['Boundary / Edge cases','values exactly at the limits'],['Negative','wrong or missing input is rejected'],['Fault injection','simulated failures: lost sensor, missing file, no network'],
            ['Regression','the same tests re-check every change'],['Smoke','the program loads and starts'],['Mutation','Protection score: planted mistakes the tests must catch']]).map(([t,h])=><span key={t} className="type-chip" title={h}>✓ {t}</span>)}
          {chosenDepth==='thorough'&&<span className="type-chip extra" title="extra tests for code the first tests did not reach">✓ Coverage gaps</span>}
          {!profile&&<span className="test-types-note">More types are added once the language is detected (Python, or C/C++ firmware with hardware fakes and memory checks).</span>}
        </div>
        <button className={'button '+(drafts.length?'secondary':'primary-cta')} disabled={!!actionBusy||!!job} onClick={()=>void start()}>
          {job?'Working…':profile?.environment?'Generate new tests':'Start: generate tests'}
        </button>
        {latestRun?.suite_id&&<button className="button secondary" disabled={!!actionBusy} onClick={handleExportLocal}>Save tests into my project</button>}
        {latestRun?.suite_id&&!repo.startsWith('local/')&&<button className="button secondary" disabled={!!actionBusy} onClick={handlePushGitHub}>Open a GitHub pull request</button>}
        {estimate&&!job&&<p className="field-help estimate-note">{targets.length} file{targets.length>1?'s':''} · {estimate} the first time; unchanged files are reused next time.</p>}
      </div>
      {found&&<div className="notice" role="region" aria-label="What was found" style={{marginTop:'16px'}}>
        <h3>Found: {found.provider_id==='c-host'?'embedded firmware (C/C++)':'a Python project'}</h3>
        {found.provider_id==='c-host'&&<p>{found.discovery.chip?'Chip '+found.discovery.chip+' · ':''}{found.discovery.chip_family} · {found.discovery.testable_modules} files to test</p>}
        <label htmlFor="project-kind">Not right? Change the kind of project</label>
        <select id="project-kind" value={found.provider_id} disabled={!!actionBusy} onChange={e=>void changeKind(e.target.value)}><option value="c-host">Embedded firmware (C/C++)</option><option value="python-pytest">Python</option></select>
        {found.provider_id==='c-host'&&(found.accepted?<p><b>System file ready:</b> {found.accepted} accepted rule(s) will be the expected behaviour.</p>
          :<p><b>The system file says what the device should do.</b> Without it, the tests can only compare the code with itself. Upload it, accept its rules, then start here again.</p>)}
        <div className="action-group">
          {found.provider_id==='c-host'&&!found.accepted&&<a className="button primary-cta" href={'#requirements/'+encodeURIComponent(repo)}>Add the system file</a>}
          <button className={'button '+(found.provider_id==='c-host'&&!found.accepted?'secondary':'primary-cta')} disabled={!!actionBusy||!!job} onClick={()=>void handleAutoPipeline(found)}>{found.provider_id==='c-host'&&!found.accepted?'Continue without it':'Yes, start'}</button>
          <button className="button secondary" onClick={()=>setFound(undefined)}>Cancel</button></div>
      </div>}
      <details className="advanced-settings" style={{marginTop:'16px'}}>
        <summary>Advanced: AI models, environment and choosing files</summary>
        <div style={{display:'grid',gap:'12px',marginTop:'12px'}}>
          <ModelSelector/>
          <div className="action-group" style={{display:'flex',flexWrap:'wrap',gap:'8px'}}>
            {profile&&<a className="button secondary" href={'#execution/'+profile.id+'/generate'}>Choose which files to test</a>}
            {profile&&<a className="button secondary" href={'#execution/'+profile.id}>Environment &amp; past runs</a>}
          </div>
        </div>
      </details>
    </section>

    <section className="project-metrics" style={{display:'grid',gridTemplateColumns:'repeat(auto-fit, minmax(200px, 1fr))',gap:'12px',margin:'18px 0'}}>
      <article className="metric-card">
        <p className="metric-label">Latest run</p>
        <strong className={'metric-value '+(latestRun?(hasFailures?'metric-bad':'metric-good'):'')}>{latestRun?`${passRate}% passed`:'Not run yet'}</strong>
        <span className="metric-note">{latestRun?statusText(latestRun.status):'Results appear here after your first run'}</span>
      </article>
      <article className="metric-card">
        <p className="metric-label">Passing tests</p>
        <strong className="metric-value">{totalVerified}</strong>
        <span className="metric-note">{latestRun?.suite_id?'from your approved tests':'from the project’s own tests'}</span>
      </article>
      <article className="metric-card">
        <p className="metric-label">Code the tests reach</p>
        <strong className="metric-value">{latestRun?.coverage?latestRun.coverage.percent_covered_display+'%':'—'}</strong>
        <span className="metric-note">{latestRun?.coverage?`${latestRun.coverage.covered_lines} of ${latestRun.coverage.num_statements} lines`:profile?`${targets.length} file${targets.length===1?'':'s'} can be tested`:'Counted on the first run'}</span>
      </article>
      <article className="metric-card">
        <p className="metric-label">Where tests run</p>
        <strong className="metric-value" style={{fontSize:'20px'}}>{!profile?.environment?'Set up on first run':['docker-linux','docker-cpp'].includes(String(profile.environment.target))?'Sealed container':'Separate environment'}</strong>
        <span className="metric-note">{!profile?'Chosen for the language found: Python, or C/C++ firmware with fake hardware':firmware?'Built on this computer with fake hardware; no board needed':profile.environment?.target==='docker-linux'?'Fully isolated from this computer':'Your own Python setup is never changed'}</span>
      </article>
    </section>

    {firmware&&repo.startsWith('local/')&&<VirtualBoard key={repo} repo={repo}/>}

    {targets.length>0&&<details className="surface files-panel">
      <summary><span className="eyebrow">Files in this project</span><strong style={{display:'block',fontSize:'18px',color:'var(--ink)',marginTop:'2px'}}>{targets.length} file{targets.length===1?'':'s'} Tracefold can test</strong></summary>
      <p style={{margin:'10px 0'}}>Tracefold writes tests for each file separately. To test only some of them, use “Choose which files to test” under Advanced.</p>
      <div style={{overflowX:'auto'}}>
        <table className="clean-table">
          <thead><tr><th>File</th><th>What it contains</th></tr></thead>
          <tbody>{targets.map(target=><tr key={target.id}><td className="mono">{target.id}</td><td>{target.description||target.label}</td></tr>)}</tbody>
        </table>
      </div>
    </details>}

    {latestRun&&latestRun.tests&&latestRun.tests.length>0&&(()=>{
      const failing=latestRun.tests.filter(t=>t.status==='failed'||t.status==='error')
      const passed=latestRun.tests.filter(t=>t.status==='passed').length
      const name=(id:string)=>id.split('::').pop()||id
      const sentence=(id:string)=>descriptions[name(id)]||name(id).replace(/^test_?\d*_?/,'').replaceAll('_',' ')
      const reason=(detail:string)=>{const lines=detail.split('\n').map(l=>l.trim()).filter(Boolean);const errors=lines.filter(l=>l.startsWith('E ')).map(l=>l.slice(2).trim());const main=errors.find(l=>!/^[+?-]/.test(l))||errors.at(-1);return (main||lines.at(-1)||'').slice(0,160)}
      return <section className="surface results-summary">
        <div className="section-heading">
          <div><p className="eyebrow">Latest results</p>
            <h2 style={{margin:0}}>{failing.length?`${failing.length} of ${latestRun.tests.length} behaviours do not work as expected`:`All ${latestRun.tests.length} behaviours work as expected`}</h2></div>
          {profile&&<a className="button primary-cta" href={'#execution/'+profile.id+'/'+latestRun.id}>See all results and explanations →</a>}
        </div>
        <div className="result-bar" aria-hidden="true"><span style={{width:`${latestRun.tests.length?passed/latestRun.tests.length*100:0}%`}}/></div>
        <p className="field-help">{passed} working · {failing.length} not working{latestRun.coverage?` · the tests reach ${latestRun.coverage.percent_covered_display}% of the code`:''}</p>
        {failing.length>0&&<ul className="failing-list">
          {failing.slice(0,5).map(t=><li key={t.id}><strong>{sentence(t.id)}</strong><span>{reason(t.detail)}</span></li>)}
        </ul>}
        {failing.length>5&&<p className="field-help">and {failing.length-5} more on the results page.</p>}
      </section>
    })()}

    {profile&&profile.runs.length>0&&<section className="surface">
      <div className="section-heading">
        <div>
          <p className="eyebrow">History</p>
          <h2 style={{margin:0}}>Recent runs</h2>
        </div>
        <span>{profile.runs.length} run{profile.runs.length===1?'':'s'}</span>
      </div>

      <ul className="run-list">{[...profile.runs].reverse().slice(0,5).map((r,idx)=><li key={r.id}>
        <a href={'#execution/'+profile.id+'/'+r.id}>
          <strong>Run {profile.runs.length-idx}</strong>
          <span className="run-when">{timeLabel(r.completed_at)}</span>
          <StatusBadge status={r.status}/>
          <span className="run-tests">{r.summary?`${r.summary.passed} working · ${r.summary.failed} not working`:r.suite_id?'Your approved tests':'Project’s own tests'}</span>
          <span className="run-open" aria-hidden="true">→</span>
        </a></li>)}</ul>
    </section>}
  </div>
}
