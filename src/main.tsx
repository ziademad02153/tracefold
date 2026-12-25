import {Welcome,startDemo} from './Welcome'
import {ServerStatus} from './ServerStatus'
import { useEffect, useRef, useState } from 'react'
import { createRoot } from 'react-dom/client'
import './style.css'
import './theme.css'
import { api } from './api'
import { Workbench } from './Workbench'
import type { ExecutionActivity } from './executionTypes'
import { RepositoryExecution } from './RepositoryExecution'
import { PythonEnvironmentForm, pythonDefaults } from './providers/PythonEnvironmentForm'
import {PythonGenerationOptions} from './providers/PythonGenerationOptions'
import { CppEnvironmentForm, cppDefaults } from './providers/CppEnvironmentForm'
const providerViews = {'python-pytest': {label:'Python / pytest', Editor:PythonEnvironmentForm, defaults:pythonDefaults,supportsGeneration:true,GenerationOptions:PythonGenerationOptions},
  'c-host': {label:'C / C++ firmware', Editor:CppEnvironmentForm, defaults:cppDefaults,supportsGeneration:true,GenerationOptions:PythonGenerationOptions}}
import { ProjectHome, ProjectNavigation } from './ProjectHome'
import { ProjectRuns } from './ProjectRuns'
import { Requirements } from './Requirements'
import {ProjectGeneratedTests} from './ProjectGeneratedTests'
import {StatusBadge} from './executionUi'
import {ProjectActions} from './ProjectActions'
import {downloadText} from './download'

type Repo = {name:string; description:string}
type Pull = {number:number; title:string; base:string; head:string}
type Saved = Pick<Pull,'number'|'title'> & {id:string; head?:string}
type AIReview = {status:'running'|'completed'|'failed'; error?:string; result?:{
  model:string; completed_at:string; seconds:number; scope:string;
  findings:{file:string;line:number;title:string;explanation:string;suggestion:string}[]
}}
type Report = Pull & {id:string; repo:string; diff:string; ai_review?:AIReview; source:string; checks:{version:string; status:string; log:string}[]}


function App() {
  const [repoInput,setRepoInput] = useState('')
  const [connectMode, setConnectMode] = useState<'local' | 'github'>('local')
  const [hash,setHash] = useState(location.hash.slice(1))
  const [executionActivity,setExecutionActivity]=useState<ExecutionActivity[]>()
  const [repos,setRepos] = useState<Repo[]>([])
  const [pulls,setPulls] = useState<Pull[]>([])
  const [saved,setSaved] = useState<Saved[]>([])
  const [report,setReport] = useState<Report>()
  const [error,setError] = useState('')
  const [loading,setLoading] = useState(true)
  const [pending,setPending] = useState(false)
  const mutation=useRef(false)
  const [projectSearch,setProjectSearch]=useState('')
  const [reviewing,setReviewing] = useState(false)
  const [rawPage, id='', focusRunId='', focusSuiteId=''] = hash.split('/')
  const aliases:Record<string,string> = {'results':'runs','repository-tests':'tests','pulls':'ai-review'}
  const page = rawPage === '' ? 'projects' : aliases[rawPage] || rawPage
  let project = ''
  let invalidRoute = !['projects','connect','project','history','report','testing','generated','test-session','ai-review','runs','tests','execution','requirements'].includes(page)
  if (page === 'project' || page === 'history' || page === 'testing' || page === 'generated' || page === 'ai-review' || page === 'runs' || page === 'tests' || page === 'requirements') {
    try { project = decodeURIComponent(id) } catch { invalidRoute = true }
    if (!project) invalidRoute = true
  }
  if ((page === 'report' || page === 'test-session' || page === 'execution') && !id) invalidRoute = true
  const heading = useRef<HTMLHeadingElement>(null)
  const [refreshVersion,setRefreshVersion] = useState(0)
  const [pullError,setPullError] = useState('')
  const [projectNotice,setProjectNotice]=useState('')
  useEffect(()=>{const refresh=(event:Event)=>{setProjectNotice('Deleted '+String((event as CustomEvent).detail)+' from Tracefold. The GitHub repository was not changed.');setRefreshVersion(v=>v+1)};window.addEventListener('tracefold:projects-changed',refresh);return()=>window.removeEventListener('tracefold:projects-changed',refresh)},[])
  const [pendingKey,setPendingKey] = useState('')
  const repoPath = 'repo=' + encodeURIComponent(project)

  useEffect(() => {
    const change = () => setHash(location.hash.slice(1))
    window.addEventListener('hashchange',change)
    return () => window.removeEventListener('hashchange',change)
  },[])

  useEffect(() => {
    let active = true
    setLoading(true)
    setError('')
    setReport(undefined)
    setRepos([])
    setPulls([])
    setSaved([])
    setPullError('')
    if (invalidRoute) { setLoading(false); return }
    async function load() {
      try {
        if (page === 'report') {
          const data = await api<Report>('reports/' + encodeURIComponent(id))
          if (active) setReport(data)
        } else if (page === 'history') {
          const data = await api<Saved[]>('reports?' + repoPath)
          if (active) setSaved(data)
        } else if (page === 'ai-review') {
          const results = await Promise.allSettled([
            api<Pull[]>('pulls?' + repoPath),api<Saved[]>('reports?' + repoPath),
          ])
          if (active) {
            const [pullResult,savedResult] = results
            if (pullResult.status === 'fulfilled') setPulls(pullResult.value)
            else setPullError(pullResult.reason instanceof Error ? pullResult.reason.message : 'Could not load pull requests.')
            if (savedResult.status === 'fulfilled') setSaved(savedResult.value)
            else setError('Could not load saved reports. Try refreshing the list.')
          }
        } else if (page === 'projects') {
          const [projects,activity] = await Promise.allSettled([api<Repo[]>('projects'),api<ExecutionActivity[]>('executions/activity')])
          if (projects.status==='rejected') throw projects.reason
          if (active) {
            setRepos(projects.value.filter(repo => repo.name !== 'tracefold-demo/retry-service'))
            setExecutionActivity(activity.status==='fulfilled'?activity.value:undefined)
          }
        }
      } catch (failure) {
        if (active) setError(String(failure instanceof Error ? failure.message : failure))
      } finally {
        if (active) setLoading(false)
      }
    }
    void load()
    return () => { active = false }
  },[page,id,repoPath,invalidRoute,refreshVersion])

  useEffect(() => {
    document.title = (invalidRoute ? 'Page not found' : title) + ' · Tracefold'
    heading.current?.focus()
    window.scrollTo(0, 0)
  },[hash,page])

  useEffect(() => {
    if (page !== 'report' || report?.ai_review?.status !== 'running') return
    let active = true
    const timer = window.setInterval(() => {
      api<Report>('reports/' + encodeURIComponent(id))
        .then(data => { if (active && location.hash === '#report/' + id) setReport(data) })
        .catch(() => { if (active) setError('Could not refresh review status. Reload this report to reconnect.') })
    }, 2500)
    return () => { active = false; window.clearInterval(timer) }
  },[page,id,report?.ai_review?.status])

  async function reviewWithAI() {
    if (!report) return
    const reportId = report.id
    setReviewing(true)
    setError('')
    setReport({...report, ai_review:{...report.ai_review, status:'running', error:undefined}})
    try {
      const updated = await api<Report>('reports/' + reportId + '/ai', {})
      if (location.hash === '#report/' + reportId) setReport(updated)
    } catch (failure) {
      if (location.hash === '#report/' + reportId) {
        setError(failure instanceof Error ? failure.message : String(failure))
        // Re-fetch the durable status. A network failure may occur after the review was saved.
        try {
          const updated = await api<Report>('reports/' + reportId)
          if (location.hash === '#report/' + reportId) setReport(updated)
        } catch {}
      }
    } finally {
      setReviewing(false)
    }
  }

  async function mutate(action: () => Promise<string>, key = 'connect') {
    if(mutation.current)return
    mutation.current=true
    const origin = location.hash
    setPendingKey(key)
    setPending(true)
    setError('')
    try {
      const destination = await action()
      if (location.hash === origin) location.hash = destination
    } catch (failure) {
      if (location.hash === origin) setError(failure instanceof Error ? failure.message : String(failure))
    } finally {
      mutation.current=false
      setPending(false)
    }
  }

  const projectLink = (repo:string) => '#project/' + encodeURIComponent(repo)
  // Project pages carry their own header (name, actions, tabs); the generic page title is kept only for screen readers.
  const projectPage = !invalidRoute && ['project','runs','execution','tests','generated','ai-review','history','test-session','report'].includes(page)
  const title = (page === 'tests'||page === 'generated') ? 'Tests' : page === 'execution' ? (focusRunId==='generate'?'Review tests':focusRunId?'Run results':'Test setup') : page === 'testing' ? 'Focused file testing' : page === 'test-session' ? 'Test suite and evidence' : page === 'connect' ? 'Add a project' :
    page === 'history' ? 'Saved code reviews' : page === 'ai-review' ? 'Pull request review' : page === 'project' ? 'Project' : page === 'runs' ? 'Run history' : page === 'requirements' ? 'System file' : page === 'report' ? 'AI review report' : 'Projects'

  return <>
    <a className="skip-link" href="#main-content" onClick={event => { event.preventDefault(); document.getElementById("main-content")?.focus() }}>Skip to content</a>
    <header><a className="brand" href="#projects"><span className="mark" aria-hidden="true"><svg width="24" height="24" viewBox="0 0 24 24" fill="none"><path d="M4 5h15l-5 5H9v4h5l-5 5H4z" stroke="currentColor" strokeWidth="1.7" strokeLinejoin="round"/><circle cx="18" cy="17" r="2" fill="currentColor"/></svg></span>Tracefold</a><nav aria-label="Main navigation"><a href="#projects" aria-current={page === "projects" ? "page" : undefined}>Projects</a><a href="#connect" aria-current={page === "connect" ? "page" : undefined}>Add project</a></nav><ServerStatus/></header>
    <main id="main-content" tabIndex={-1}>
      {!projectPage&&page!=='projects'&&page!==''&&<p className="eyebrow"><a href="#projects">Projects</a> / {title}</p>}
      <div className="row hero" style={projectPage?{position:'absolute',width:1,height:1,overflow:'hidden',clip:'rect(0 0 0 0)'}:undefined}><h1 tabIndex={-1} ref={heading}>{invalidRoute ? "Page not found" : title}</h1>{(page === '' || page === 'projects') && <a className="button" href="#connect">Add project →</a>}</div>
      {!invalidRoute && (page==='ai-review'||page==='history') && <ProjectNavigation repo={project} active="ai-review"/>}
      {invalidRoute && <p className="error">This page address is invalid. <a href="#projects">Return to repositories</a>.</p>}
      {!invalidRoute && (page==='projects'||page==='connect') && <div className="workspace-intro"><p className="page-help">{page==='projects'?"Your projects. Open one to generate tests, review them in plain language and see what fails and why.":"Add a project folder from this computer or a public GitHub repository."}</p></div>}
      {pending && <p role="status">Working… Your repository or report is being prepared.</p>}
      {error && <p className="error" role="alert">{error}</p>}
      {error&&['projects','report','history','ai-review'].includes(page)&&<button className="button secondary" disabled={loading||pending||reviewing} onClick={()=>setRefreshVersion(v=>v+1)}>Retry loading page</button>}
      {page==='projects'&&projectNotice&&<p className="notice" role="status">{projectNotice}</p>}
      {loading && <p role="status">Loading…</p>}
      {!loading && !error && (page === '' || page === 'projects' ) && repos.length === 0 && <Welcome/>}
      {!loading && !error && (page === '' || page === 'projects' ) && repos.length > 0 && !repos.some(r=>r.name==='local/demo-oven') && <p className="field-help">New here? <button className="link-button" onClick={()=>void startDemo()}>Try the demo project</button> to see a full test run in a few minutes.</p>}
      {page === 'connect' && !invalidRoute && <form className="surface" onSubmit={event => {
        event.preventDefault()
        void mutate(async () => {
          const repo = await api<Repo>('projects', {repo:repoInput.trim()})
          return projectLink(repo.name)
        })
      }}>
        <div style={{display:'flex',gap:'8px',marginBottom:'18px'}}>
          <button type="button" className={`button ${connectMode==='local'?'':'secondary'}`} onClick={()=>{setConnectMode('local');setRepoInput('')}}>
            Folder on this computer
          </button>
          <button type="button" className={`button ${connectMode==='github'?'':'secondary'}`} onClick={()=>{setConnectMode('github');setRepoInput('')}}>
            GitHub repository
          </button>
        </div>

        {connectMode === 'local' ? <>
          <h2>Add a project folder</h2>
          <p>Paste the path of a project folder on this computer: C/C++ firmware or Python (e.g. <code>E:\Projects\MyApp</code>, <code>C:\Users\...\app</code>, or <code>./my_app</code>). Tracefold reads the code, writes draft tests for you to review, and runs them in a separate environment so your own setup is not changed.</p>
          <label htmlFor="repo-url">Folder path</label>
          <div className="row">
            <input id="repo-url" disabled={pending} required placeholder="E:\Projects\MyApp or ./path" value={repoInput} onChange={event => setRepoInput(event.target.value)} />
            <button className="button" disabled={pending||!repoInput.trim()}>{pending ? 'Importing…' : 'Add project'}</button>
            <a href="#projects">Cancel</a>
          </div>
        </> : <>
          <h2>Add a GitHub repository</h2>
          <p>Paste the repository link (for example https://github.com/owner/project). Only public repositories are supported for now.</p>
          <label htmlFor="repo-url">GitHub repository</label>
          <div className="row">
            <input id="repo-url" disabled={pending} required placeholder="https://github.com/owner/repo" value={repoInput} onChange={event => setRepoInput(event.target.value)} />
            <button className="button" disabled={pending||!repoInput.trim()}>{pending ? 'Connecting…' : 'Add repository'}</button>
            <a href="#projects">Cancel</a>
          </div>
        </>}
      </form>}
      {!invalidRoute && page==='generated'&&<ProjectGeneratedTests key={hash} repo={project} views={providerViews}/>}
      {!invalidRoute && (page === 'testing' || page === 'test-session') && <Workbench key={hash} repo={page === 'testing' ? project : undefined} sessionId={page === 'test-session' ? id : undefined} focusRunId={focusRunId}/>}
      {!invalidRoute && (page==='tests'||page==='execution') && <RepositoryExecution key={hash} repo={page==='tests'?project:undefined} profileId={page==='execution'?id:undefined} views={providerViews} focusRunId={focusRunId} focusSuiteId={focusSuiteId} templateId={page==='tests'&&focusRunId==='copy'?focusSuiteId:undefined}/>}
      {page==='projects'&&<div className="management-search"><label htmlFor="project-search" className="visually-hidden">Find a project</label><div className="row"><input id="project-search" type="search" value={projectSearch} onChange={e=>setProjectSearch(e.target.value)} placeholder="Search projects"/>{projectSearch&&<button className="button secondary small" onClick={()=>setProjectSearch('')}>Clear</button>}</div>{!loading&&!error&&repos.length>0&&!repos.some(r=>r.name.toLowerCase().includes(projectSearch.toLowerCase()))&&<p>No projects match this search. Clear the search to show your connected projects.</p>}</div>}
      {page==='projects'&&repos.filter(repo=>repo.name.toLowerCase().includes(projectSearch.toLowerCase())).map(repo => {
        const repoActivity=executionActivity?.find(item=>item.repo===repo.name)
        const local=repo.name.startsWith('local/')
        return <article className="surface project-card" key={repo.name}>
          <span className={'project-icon'+(local?' folder':'')} aria-hidden="true">{local
            ?<svg width="20" height="20" viewBox="0 0 24 24" fill="none"><path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z" stroke="currentColor" strokeWidth="1.7" strokeLinejoin="round"/></svg>
            :<svg width="20" height="20" viewBox="0 0 24 24" fill="currentColor"><path d="M12 2a10 10 0 0 0-3.16 19.49c.5.09.68-.22.68-.48v-1.7c-2.78.6-3.37-1.34-3.37-1.34-.45-1.16-1.11-1.47-1.11-1.47-.91-.62.07-.6.07-.6 1 .07 1.53 1.03 1.53 1.03.9 1.52 2.34 1.08 2.91.83.09-.65.35-1.09.63-1.34-2.22-.25-4.55-1.11-4.55-4.94 0-1.09.39-1.98 1.03-2.68-.1-.25-.45-1.27.1-2.65 0 0 .84-.27 2.75 1.02a9.6 9.6 0 0 1 5 0c1.91-1.29 2.75-1.02 2.75-1.02.55 1.38.2 2.4.1 2.65.64.7 1.03 1.59 1.03 2.68 0 3.84-2.34 4.69-4.57 4.93.36.31.68.92.68 1.85v2.74c0 .27.18.58.69.48A10 10 0 0 0 12 2z"/></svg>}</span>
          <div className="project-card-body"><h2><a href={projectLink(repo.name)}>{local?repo.name.slice(6):repo.name.split('/').pop()}</a></h2>
            <p className="project-card-meta">{local?'Folder on this computer':'GitHub · '+repo.name.split('/')[0]}{executionActivity?<> · {repoActivity?.suite_count?`${repoActivity.suite_count} test set${repoActivity.suite_count>1?'s':''}`:'no tests yet'} · {repoActivity?.run_count?`${repoActivity.run_count} run${repoActivity.run_count>1?'s':''}`:'not run yet'}</>:null}</p></div>
          {repoActivity?.latest_run?<StatusBadge status={repoActivity.latest_run.status}/>:<span className="badge">{executionActivity?'Not tested yet':'Activity unavailable'}</span>}
          <div className="project-card-actions"><a className="button secondary small" href={projectLink(repo.name)}>Open</a><ProjectActions repo={repo.name}/></div></article>
      })}
      {!invalidRoute && page==='project' && <ProjectHome key={project} repo={project}/>}
      {!invalidRoute && page==='runs' && <ProjectRuns key={project} repo={project}/>}
      {!invalidRoute && page==='requirements' && <Requirements key={project} repo={project}/>}
      {page === 'history' && !invalidRoute && <>
        <div className="row section"><h2>{project}</h2><a className="button secondary" href={'#ai-review/'+encodeURIComponent(project)}>Review another pull request →</a></div>
        {!loading && !error && saved.length === 0 && <p>No saved reports yet. Select a pull request to create your first report.</p>}
        {saved.map(item => <article className="surface row" key={item.id}>
          <div><h2>PR #{item.number} · {item.title}</h2><p>Saved change {item.head?.slice(0,7) || item.id.slice(0,8)} · Report {item.id.slice(0,8)}</p></div>
          <a className="button" href={'#report/' + item.id}>Open review →</a>
        </article>)}
      </>}
      {page === 'ai-review' && !invalidRoute && <>
        <p className="page-help">The AI reads a pull request (a proposed code change on GitHub) and points out likely problems. This is advice, not a test result.</p>
        <div className="row section"><div><h2>{project}</h2><p>The 30 most recently updated pull requests.</p></div><button className="button secondary" disabled={pending || loading} onClick={() => setRefreshVersion(value => value + 1)}>Refresh list</button></div>
        {pullError && <p className="error" role="alert">{pullError} Saved reports remain available below.</p>}
        {!loading && !pullError && pulls.length === 0 && <div className="surface empty"><h2>No pull requests to review yet</h2><p>This project has no pull requests on GitHub. You can still test it from the project page.</p><div className="action-group"><a className="button primary-cta" href={'#project/'+encodeURIComponent(project)}>Test the project →</a><a className="button secondary" href={"https://github.com/" + project + "/pulls"} target="_blank" rel="noreferrer">View pull requests on GitHub ↗</a></div></div>}
        {pulls.map(pull => <article className="surface row" key={pull.number}><div><h2>#{pull.number} · {pull.title}</h2><p>Base {pull.base.slice(0,7)} / Head {pull.head.slice(0,7)}</p></div>
          <button className="button" disabled={pending} onClick={() => void mutate(async () => {
            const created = await api<Report>('reports',{repo:project,number:pull.number})
            return '#report/' + created.id
          }, String(pull.number))}>{pending && pendingKey === String(pull.number) ? 'Preparing report…' : 'Open change report →'}</button>
        </article>)}
        <h2 className="section">Saved reports</h2>
        {!loading && !error && saved.length === 0 && <p>No saved reports for this repository yet.</p>}
        {saved.map(item => <article className="surface row" key={item.id}><div><h2>#{item.number} · {item.title}</h2><p>Snapshot {item.head?.slice(0,7) || item.id.slice(0,8)} · Report {item.id.slice(0,8)}</p></div><a href={'#report/' + item.id}>Open report →</a></article>)}
      </>}
      {report && <>
        <ProjectNavigation repo={report.repo} active="ai-review"/>
        <p className="section"><a href={projectLink(report.repo)}>{report.repo}</a> / PR #{report.number}</p>
        <div className="action-group"><a className="button secondary" href={'#ai-review/'+encodeURIComponent(report.repo)}>Back to PR reviews →</a><button className="button secondary" onClick={()=>downloadText('tracefold-review-'+report.id+'.json',JSON.stringify(report,null,2),'application/json')}>Download AI review report</button><a className="button secondary" href={'#tests/'+encodeURIComponent(report.repo)}>Run repository tests →</a></div>
        <div className="row"><h2 className="report-title">{report.title}</h2><span className="badge">Saved · {report.source}</span></div>

        <section className="surface ai-section" aria-labelledby="ai-title">
          <div className="row result-header"><div>
            <p className="eyebrow">AI review result</p>
            <h2 id="ai-title" className="result-title">
              {report.ai_review?.result
                ? report.ai_review.result.findings.length + ' potential issue' + (report.ai_review.result.findings.length === 1 ? '' : 's') + ' found'
                : report.ai_review?.status === 'running' ? 'Review in progress'
                : report.ai_review?.status === 'failed' ? 'Review could not finish'
                : 'Ready to review this change'}
            </h2>
          </div>
            <button className="button" disabled={reviewing || report.ai_review?.status === 'running' || report.diff.length > 28000 || !report.diff.trim()}
              onClick={() => void reviewWithAI()}>
              {reviewing || report.ai_review?.status === 'running' ? 'Reviewing with Gemma…' : report.ai_review?.status === 'failed' ? 'Retry AI review' : report.ai_review?.result ? 'Run AI review again' : 'Review with AI'}
            </button>
          </div>
          {!report.ai_review?.result && <p>Ask Gemma to identify potential bugs, explain their impact and suggest fixes. Uses the company network.</p>}
          {!report.diff.trim() && <p className="muted">This report has no text diff for AI review.</p>}
          {report.diff.length > 28000 && <p className="error">This change exceeds the current 28,000-character review limit. Choose a smaller PR.</p>}
          {report.ai_review?.status === 'running' && <p className="progress" role="status">Gemma is reviewing this change. You can refresh this page to check its saved status.</p>}
          {report.ai_review?.status === 'failed' && <p className="error" role="alert">{report.ai_review.error}</p>}
          {report.ai_review?.result && <>
            {report.ai_review.status !== 'completed' && <p className="previous-result">Showing the previous saved result{report.ai_review.status === 'running' ? ' while a new review runs.' : '. The latest attempt failed.'}</p>}
            <p className="result-guidance">{report.ai_review.result.findings.length > 0
              ? 'Check each issue below before merging this change. Each card shows the location, impact and suggested fix.'
              : 'Gemma did not identify a concrete problem in this change. This does not verify that the change is correct.'}</p>
            <p className="review-meta">{report.ai_review.result.model} · Saved {new Date(report.ai_review.result.completed_at).toLocaleString()} · {report.ai_review.result.seconds}s</p>
            {report.ai_review.result.findings.length === 0 && <p className="empty-result">Next step — run your tests and complete a human review before merging.</p>}
            {report.ai_review.result.findings.map((finding,index) => <article className="finding" key={index}>
              <p className="issue-number">Potential issue {index + 1}</p>
              <h3>{finding.title}</h3>
              <dl className="issue-details">
                <div><dt>Where is it?</dt><dd className="location"><code>{finding.file}</code> · Line {finding.line}</dd></div>
                <div><dt>Impact and cause</dt><dd>{finding.explanation}</dd></div>
                <div className="suggestion"><dt>Suggested fix or verification</dt><dd>{finding.suggestion}</dd></div>
              </dl>
            </article>)}
          </>}
          {!report.ai_review && <p className="muted">No AI review saved yet.</p>}
          {report.ai_review?.result && <p className="result-scope">Reviewed the saved code changes only. These are AI suggestions; tests were not run by this review.</p>}
        </section>
        <details className="surface commits"><summary>Compared versions</summary><p>Base <code>{report.base}</code></p><p>Head <code>{report.head}</code></p></details>
        <div className="grid">
          <article className="surface code-panel"><h2>Changed code</h2><p className="muted">Removed lines are red. Added lines are green.</p><pre className="diff-view">{report.diff.split('\n').map((line,index) => <span className={line.startsWith('+++') || line.startsWith('---') || line.startsWith('diff ') || line.startsWith('@@') ? 'diff-header' : line.startsWith('+') ? 'diff-added' : line.startsWith('-') ? 'diff-removed' : ''} key={index}>{line || ' '}</span>)}</pre></article>
          <article className="surface"><h2>Test and CI evidence</h2>{report.checks.map(check => <details key={check.version} open={check.status === 'Failed'}>
            <summary>{check.version} · <strong className={check.status.toLowerCase()}>{check.status}</strong></summary><pre>{check.log}</pre>
          </details>)}<p className="muted">{report.checks.length ? "Sample evidence from the GitHub demo fixture." : "Check results have not been imported. This report contains the GitHub diff and commits."}</p></article>
        </div>
      </>}
    </main>
  </>
}

createRoot(document.getElementById('root')!).render(<App />)
