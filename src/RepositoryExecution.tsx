import {ErrorNotice} from './ErrorNotice'
import {runJob,type Job} from './jobs'
import {JobProgress} from './JobProgress'
import {useEffect,useRef,useState} from 'react'
import {api} from './api'
import {ProjectNavigation} from './ProjectHome'
import type {Discovery,ExecutionProfile,ProviderView} from './executionTypes'
import {RepositorySuiteFlow} from './RepositorySuiteFlow'
import {ExecutionResults} from './ExecutionResults'
import {StatusBadge,showRun,timeLabel} from './executionUi'

export function RepositoryExecution({repo,profileId,views,focusRunId,focusSuiteId,templateId}:{repo?:string;profileId?:string;views:Record<string,ProviderView>;focusRunId?:string;focusSuiteId?:string;templateId?:string}){
  const [providers,setProviders]=useState<{id:string;version:string}[]>([]),[provider,setProvider]=useState('')
  const [ref,setRef]=useState(repo?.startsWith('local/')?'local':'main'),[component,setComponent]=useState('.')
  const [discovery,setDiscovery]=useState<Discovery>(),[config,setConfig]=useState<Record<string,unknown>>({})
  const [profiles,setProfiles]=useState<ExecutionProfile[]>([]),[profile,setProfile]=useState<ExecutionProfile>()
  const [pipelineJob,setPipelineJob]=useState<Job>()
  const [historyUnavailable,setHistoryUnavailable]=useState(false)
  const [busy,setBusy]=useState(''),[childBusy,setChildBusy]=useState(''),[loading,setLoading]=useState(true),[error,setError]=useState(''),[version,setVersion]=useState(0)
  const operation=useRef(false)
  const template=useRef<ExecutionProfile|undefined>(undefined)
  useEffect(()=>{
    let active=true;setLoading(true);setError('')
    async function load(){try{
      if(profileId){const item=await api<ExecutionProfile>('executions/profiles/'+profileId);if(active)setProfile(item)}
      else if(repo){const [items,history,original]=await Promise.allSettled([api<{id:string;version:string}[]>('executions/providers'),api<ExecutionProfile[]>('executions/profiles?repo='+encodeURIComponent(repo)),templateId?api<ExecutionProfile>('executions/profiles/'+templateId):Promise.resolve(undefined)]);if(active){const failures=[];if(items.status==='fulfilled'){setProviders(items.value);setProvider(items.value[0]?.id||'')}else failures.push('Execution providers could not be loaded. Retry to continue setup.');if(history.status==='fulfilled'){const list=history.value;setProfiles([...list].reverse());setHistoryUnavailable(false);if(list.length>0&&!templateId&&focusRunId!=='new'){setProfile(list[list.length-1])}}else{setHistoryUnavailable(true);failures.push('Saved environments could not be loaded. Retry before creating another configuration.');}if(original.status==='fulfilled'&&original.value){if(original.value.repo!==repo)throw new Error('This saved configuration belongs to another project. Return to Tests and choose the correct environment.');template.current=original.value;setProvider(original.value.provider_id);setRef(original.value.source.revision);setComponent(String(original.value.config.component_root||'.'))}else if(original.status==='rejected')failures.push('The configuration to copy could not be loaded.');if(failures.length)setError(failures.join(' '))}}
    }catch(f){if(active)setError(f instanceof Error?f.message:String(f))}finally{if(active)setLoading(false)}}
    void load();return()=>{active=false}
  },[repo,profileId,version,templateId])
  useEffect(()=>{
    if(!profileId||!profile||!['running','preparing','generating'].includes(profile.state))return
    let active=true
    const timer=setInterval(()=>{void api<ExecutionProfile>('executions/profiles/'+profileId).then(p=>{if(active)setProfile(p)}).catch(()=>{if(active)setError('Could not refresh the operation. Retry loading to reconnect; saved results are retained.')})},2000)
    return()=>{active=false;clearInterval(timer)}
  },[profileId,profile?.state])
  const running=!!busy||!!childBusy||!!profile&&['running','preparing','generating'].includes(profile.state)
  async function action(label:string,work:()=>Promise<void>){if(operation.current||running)return;operation.current=true;setBusy(label);setError('');try{await work()}catch(f){setError(f instanceof Error?f.message:String(f))}finally{operation.current=false;setBusy('')}}
  function completedRun(updated:ExecutionProfile){setProfile(updated);const latest=updated.runs.at(-1);if(latest)showRun(updated.id,latest.id)}
  const activeRepo=profile?.repo||repo,view=views[provider],Editor=view?.Editor
  const generating=!!profileId&&focusRunId==='generate',resultId=profileId&&focusRunId&&!generating?focusRunId:undefined
  const latest=profile?.runs.at(-1),progress=busy||childBusy||(['preparing','running','generating'].includes(profile?.state||'')?'Operation in progress':'')
  return <div className="repository-execution">
    {activeRepo&&<><div className="project-identity"><p className="eyebrow">{resultId?'Run results':generating?'Review tests':'Test setup'}</p><h2><a href={'#project/'+encodeURIComponent(activeRepo)}>{activeRepo.replace(/^local\//,'')}</a></h2></div><ProjectNavigation repo={activeRepo} active={resultId?'runs':'tests'}/></>}
    {loading&&<p role="status">Loading execution workspace…</p>}
    {error&&<div className="error" role="alert" style={{display:'flex',justifyContent:'space-between',alignItems:'center',flexWrap:'wrap',gap:'10px'}}>
      <ErrorNotice message={error}/>
      <div style={{display:'flex',gap:'8px'}}>
        <button className="button secondary" disabled={loading} onClick={()=>setVersion(v=>v+1)}>Retry</button>
        {profileId&&<button className="button secondary" onClick={()=>void action('Unlocking environment',async()=>{
          await api('executions/profiles/'+profileId+'/unlock',{},'POST').catch(()=>null);
          setVersion(v=>v+1);
        })}>Unlock environment</button>}
      </div>
    </div>}
    {progress&&<p className="progress" role="status">{progress}… Controls are locked for this environment. Leaving this page does not stop the operation; reopen it to check progress. Stopping a running operation is not available in this local version.</p>}
    {!loading&&!profile&&repo&&<>
      <section className="workflow-intro"><p className="eyebrow">Establish the baseline</p><h2>Prepare the project. Run its existing tests.</h2><p>Choose a revision and component. Review the detected configuration before the isolated environment is built.</p><p className="support-note">Available execution profile: {providers.map(p=>views[p.id]?.label||p.id).join(', ')||'not available — retry loading'}. Repository connection does not imply support for every language.</p></section>
      {template.current&&<p className="notice">Changing configuration creates a new saved setup. Earlier results and the original setup remain unchanged. <a href={'#execution/'+template.current.id}>Cancel configuration change →</a></p>}
      <form className="surface setup-form" onSubmit={e=>{e.preventDefault();void action('Inspecting repository',async()=>{setDiscovery(undefined);const d=await api<Discovery>('executions/discover',{repo,ref:ref.trim(),provider_id:provider,component:component.trim()});setDiscovery(d);setConfig(template.current&&template.current.provider_id===provider&&template.current.config.component_root===component.trim()?{...template.current.config}:views[provider]?.defaults(d.discovery)||{})})}}>
        <div className="section-heading"><div><p className="eyebrow">Step 1</p><h2>Inspect repository</h2></div></div>
        <div className="form-columns"><div><label htmlFor="repository-revision">{activeRepo?.startsWith('local/') ? 'Local revision tag' : 'Branch, tag or commit'}</label><input id="repository-revision" required maxLength={200} value={ref} disabled={running} onChange={e=>{setRef(e.target.value);setDiscovery(undefined)}}/></div><div><label htmlFor="repository-component">Component root</label><input id="repository-component" required value={component} disabled={running} onChange={e=>{setComponent(e.target.value);setDiscovery(undefined)}}/><p className="field-help">Use . for the repository root, or a package directory such as services/api.</p></div></div>
        <label htmlFor="repository-runtime-provider">Execution provider</label><select id="repository-runtime-provider" value={provider} disabled={running} onChange={e=>{setProvider(e.target.value);setDiscovery(undefined)}}>{providers.map(p=><option key={p.id} value={p.id}>{views[p.id]?.label||p.id} · v{p.version}</option>)}</select>
        <button className="button" disabled={running||!provider||!ref.trim()||!component.trim()}>Inspect repository</button>
      </form>
      {discovery&&<form className="surface" onSubmit={e=>{e.preventDefault();void action('Saving environment configuration',async()=>{const item=await api<ExecutionProfile>('executions/profiles',{repo,ref:discovery.source.revision,requested_ref:ref.trim(),provider_id:discovery.provider_id,config});location.hash='#execution/'+item.id})}}><p className="eyebrow">Step 2</p><h2>Review environment setup</h2><p>Source {discovery.source.revision.slice(0,12)} · {discovery.source.file_count} files retained.</p>{Editor?<Editor value={config} onChange={setConfig} disabled={running} discovery={discovery.discovery}/>:<p className="notice">This provider has no registered configuration view.</p>}<button className="button" disabled={running||!Editor}>Save configuration for review</button><button type="button" className="button secondary" disabled={running} onClick={()=>{if(window.confirm('Reset these unsaved settings to the detected defaults?'))setConfig(views[provider]?.defaults(discovery.discovery)||{})}}>Reset detected defaults</button><a href={template.current?'#execution/'+template.current.id:'#project/'+encodeURIComponent(repo)}>Cancel setup →</a></form>}
      <section className="surface"><div className="section-heading"><h2>Saved environments</h2><span>{historyUnavailable?'Unavailable':profiles.length+' configurations'}</span></div>{!profiles.length&&!historyUnavailable&&<p className="empty-state">No environments yet. Inspect the repository above to prepare its first execution profile.</p>}{profiles.map(p=><article className="environment-row" key={p.id}><div><h3>{p.requested_ref||'Snapshot '+p.source.revision.slice(0,12)}</h3><p>{views[p.provider_id]?.label||p.provider_id} · {p.runs.length} runs · {timeLabel(p.created_at)}</p><p className="muted">Source {p.source.revision.slice(0,12)} · Environment {p.id.slice(0,8)}</p></div><StatusBadge status={p.state}/><a className="button secondary" href={'#execution/'+p.id}>Open environment →</a></article>)}</section>
    </>}
    {profile&&<>
      <section className="environment-strip"><div><span className="eyebrow">Test setup</span><h3>{profile.requested_ref==='local'?'Project files as of '+timeLabel(profile.created_at):profile.requested_ref?'Branch '+profile.requested_ref:'Version '+profile.source.revision.slice(0,12)}</h3><p>{views[profile.provider_id]?.label||profile.provider_id} · {profile.source.revision.slice(0,12)} · Created {timeLabel(profile.created_at)}</p></div><StatusBadge status={profile.state}/>{latest&&<a className="button secondary" href={'#execution/'+profile.id+'/'+latest.id}>View latest result →</a>}<a className="button secondary" href={'#tests/'+encodeURIComponent(profile.repo)+'/copy/'+profile.id}>Change setup →</a><a className="button secondary" href={'#tests/'+encodeURIComponent(profile.repo)+'/new'}>+ New setup</a></section>
      {profile.error&&<ErrorNotice message={profile.error}/>}
      <JobProgress job={pipelineJob}/>
      {profile.state==='interrupted'&&<p className="notice">The last operation was interrupted. Earlier evidence is retained; retry preparation or execution.</p>}
      {!profile.environment&&!generating&&!resultId&&views[profile.provider_id]?.supportsGeneration&&<section className="surface auto-pipeline-card">
        <div className="section-heading">
          <div>
            <p className="eyebrow">Tests</p>
            <h2>Set up and generate tests</h2>
          </div>
          <span className="badge">Not prepared</span>
        </div>
        <p>
          Approves this configuration, installs its dependencies into an isolated environment and generates draft tests for review. Nothing runs until you approve the drafts.
        </p>
        <div className="action-group" style={{marginTop:'16px'}}>
          <button
            className="button"
            disabled={running}
            onClick={()=>void action('Preparing environment & running pipeline',async()=>{
              const updated=await runJob<ExecutionProfile&{draft_suite_id?:string}>('executions/profiles/'+profile.id+'/auto-pipeline',{profile_hash:profile.profile_hash},setPipelineJob as (j:Job)=>void).finally(()=>setPipelineJob(undefined))
              if(updated.draft_suite_id)location.hash='#execution/'+updated.id+'/generate/'+updated.draft_suite_id
              else setProfile(updated)
            })}
          >
            Prepare & generate draft tests
          </button>
          <button className="button secondary" disabled={running} onClick={()=>void action('Preparing approved environment',async()=>setProfile(await api<ExecutionProfile>('executions/profiles/'+profile.id+'/prepare',{profile_hash:profile.profile_hash})))}>
            Prepare environment only
          </button>
        </div>
        <details style={{marginTop:'14px'}}><summary>Review environment configuration details</summary><pre>{JSON.stringify(profile.config,null,2)}</pre></details>
      </section>}
      {profile.environment&&<>
        {(generating||resultId)&&<div style={{marginBottom:'16px'}}><a className="button secondary" href={'#execution/'+profile.id}>← Back to test setup</a></div>}
        {!generating&&!resultId&&<>
          {views[profile.provider_id]?.supportsGeneration&&<section className="surface auto-pipeline-card">
            <div className="section-heading">
              <div>
                <p className="eyebrow">Tests</p>
                <h2>Generate or run tests</h2>
              </div>
              <span className="badge">{profile.environment.target==='docker-linux'?'Sealed container':'Separate environment'}</span>
            </div>
            <p>
              Generates draft tests for every eligible module. Review and approve them on the next screen; only approved tests run.
            </p>
            <div className="action-group" style={{marginTop:'16px'}}>
              <button
                className="button"
                disabled={running}
                onClick={()=>void action('Running automated project pipeline',async()=>{
                  const updated=await runJob<ExecutionProfile&{draft_suite_id?:string}>('executions/profiles/'+profile.id+'/auto-pipeline',{profile_hash:profile.profile_hash},setPipelineJob as (j:Job)=>void).finally(()=>setPipelineJob(undefined))
                  if(updated.draft_suite_id)location.hash='#execution/'+updated.id+'/generate/'+updated.draft_suite_id
                  else setProfile(updated)
                })}
              >
                Generate draft tests
              </button>
              <button className="button secondary" disabled={running} onClick={()=>void action('Running existing tests',async()=>completedRun(await api<ExecutionProfile>('executions/profiles/'+profile.id+'/runs',{profile_hash:profile.profile_hash})))}>
                {profile.runs.some(r=>!r.suite_id)?'Run the project’s own tests again':'Run the project’s own tests'}
              </button>
              <a className="button secondary" href={'#execution/'+profile.id+'/generate'}>
                Choose which files to test →
              </a>
            </div>
          </section>}
        </>}
        {generating&&views[profile.provider_id]?.supportsGeneration&&<RepositorySuiteFlow profile={profile} view={views[profile.provider_id]} onProfile={completedRun} focusSuiteId={focusSuiteId} disabled={!!busy||!!childBusy||['preparing','running','generating'].includes(profile.state)} onBusyChange={setChildBusy}/>}
        {(!generating||resultId)&&<ExecutionResults profile={profile} runId={resultId}/>}
        <details className="surface environment-details"><summary>Advanced: environment details and repair</summary><p>Environment ready · {views[profile.provider_id]?.label||profile.provider_id}</p><details><summary>Approved configuration</summary><pre>{JSON.stringify(profile.config,null,2)}</pre></details><details><summary>Recorded environment manifest</summary><p className="hash">{profile.environment.id}</p><pre>{JSON.stringify(profile.environment.manifest,null,2)}</pre></details><details><summary>Environment preparation log</summary><pre>{profile.environment.log}</pre></details><section className="environment-recovery"><h3>Environment recovery</h3><p>Rebuild only if the worker image is unavailable or needs a runner update. Existing reports retain their original environment identities.</p><button className="button secondary" disabled={running} onClick={()=>void action('Rebuilding approved environment',async()=>setProfile(await api<ExecutionProfile>('executions/profiles/'+profile.id+'/prepare',{profile_hash:profile.profile_hash})))}>Rebuild approved environment</button></section></details>
      </>}
    </>}
  </div>
}
