import {useEffect,useState} from 'react'
import {api} from './api'
import {ProjectNavigation,type ProjectSummary} from './ProjectHome'
import type {ExecutionProfile} from './executionTypes'
import {StatusBadge} from './executionUi'

type Row={key:string;kind:string;status:string;date:string;revision:string;passed?:number;failed?:number;total?:number;href:string}

export function ProjectRuns({repo}:{repo:string}){
  const [rows,setRows]=useState<Row[]>([])
  const [errors,setErrors]=useState<string[]>([])
  const [loading,setLoading]=useState(true)
  const [version,setVersion]=useState(0)
  useEffect(()=>{
    let active=true
    setLoading(true);setErrors([])
    async function load(){
      const results=await Promise.allSettled([
        api<ProjectSummary[]>('testing/overview?repo='+encodeURIComponent(repo)),
        api<ExecutionProfile[]>('executions/profiles?repo='+encodeURIComponent(repo)),
      ])
      if(!active)return
      const merged:Row[]=[];const failures:string[]=[]
      if(results[0].status==='fulfilled'){
        for(const run of results[0].value[0]?.runs||[])merged.push({key:'generated:'+run.id,kind:'Earlier single-file tests',status:run.status,date:run.completed_at,revision:run.sha,passed:run.summary?.passed,failed:run.summary?.failed,total:run.summary?.total,href:'#test-session/'+run.session_id+'/'+run.id})
      }else failures.push('Generated-suite history could not be loaded. The list below may be incomplete.')
      if(results[1].status==='fulfilled'){
        for(const profile of results[1].value)for(const run of profile.runs)merged.push({key:'repository:'+run.id,kind:run.suite_id?'Your approved tests + the project’s own':'The project’s own tests',status:run.status,date:run.completed_at,revision:profile.source.revision,passed:run.summary?.passed,failed:run.summary?.failed,total:run.summary?.total,href:'#execution/'+profile.id+'/'+run.id})
      }else failures.push('Repository execution history could not be loaded. The list below may be incomplete.')
      merged.sort((a,b)=>b.date.localeCompare(a.date))
      setRows(merged);setErrors(failures);setLoading(false)
    }
    void load();return()=>{active=false}
  },[repo,version])
  return <div><h2 className="section">{repo.replace(/^local\//,'')}</h2><ProjectNavigation repo={repo} active="runs"/>
    <p className="page-help">Every time tests run, the result is saved here. Open one to see what passed, what failed and why.</p>
    {loading&&<p role="status">Loading saved runs…</p>}{errors.map(message=><p className="error" role="alert" key={message}>{message}</p>)}{!!errors.length&&<button className="button secondary" disabled={loading} onClick={()=>setVersion(v=>v+1)}>Retry saved runs</button>}
    {!loading&&!rows.length&&!errors.length&&<section className="surface"><h2>No runs yet</h2><p>Generate and approve tests on the project page, then run them.</p><a className="button primary-cta" href={'#project/'+encodeURIComponent(repo)}>Go to the project →</a></section>}
    {rows.map(run=><article className="surface row" key={run.key}><div><p className="eyebrow">{run.kind}</p><div style={{display:'flex',alignItems:'center',gap:'10px',margin:'4px 0'}}><StatusBadge status={run.status}/><strong>{new Date(run.date).toLocaleString(undefined,{dateStyle:'medium',timeStyle:'short'})}</strong></div>{run.total!==undefined?<p>{run.passed??0} of {run.total} tests passed{run.failed?` · ${run.failed} did not pass`:''}</p>:<p>Test counts were not recorded for this run.</p>}</div><a className="button secondary" href={run.href}>Open →</a></article>)}
  </div>
}
