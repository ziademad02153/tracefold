import {useEffect,useState} from 'react'
import {api} from './api'
import {ProjectNavigation} from './ProjectHome'
import type {ExecutionProfile} from './executionTypes'
import {StatusBadge} from './executionUi'

type Row={key:string;kind:string;status:string;date:string;passed?:number;failed?:number;total?:number;href:string}

export function ProjectRuns({repo}:{repo:string}){
  const [rows,setRows]=useState<Row[]>([])
  const [error,setError]=useState('')
  const [loading,setLoading]=useState(true)
  const [version,setVersion]=useState(0)
  useEffect(()=>{
    let active=true
    setLoading(true);setError('')
    async function load(){
      try{
        const profiles=await api<ExecutionProfile[]>('executions/profiles?repo='+encodeURIComponent(repo))
        if(!active)return
        setRows(profiles.flatMap(profile=>profile.runs.map(run=>({key:run.id,kind:run.suite_id?'Your approved tests + the project’s own':'The project’s own tests',status:run.status,date:run.completed_at,passed:run.summary?.passed,failed:run.summary?.failed,total:run.summary?.total,href:'#execution/'+profile.id+'/'+run.id})))
          .sort((a,b)=>b.date.localeCompare(a.date)))
      }catch{if(active)setError('Saved runs could not be loaded.')}
      finally{if(active)setLoading(false)}
    }
    void load();return()=>{active=false}
  },[repo,version])
  return <div><ProjectNavigation repo={repo} active="runs"/>
    <p className="page-help">Every time tests run, the result is saved here. Open one to see what passed, what failed and why.</p>
    {loading&&<p role="status">Loading saved runs…</p>}{error&&<><p className="error" role="alert">{error}</p><button className="button secondary" disabled={loading} onClick={()=>setVersion(v=>v+1)}>Retry saved runs</button></>}
    {!loading&&!rows.length&&!error&&<section className="surface"><h2>No runs yet</h2><p>Generate and approve tests on the project page, then run them.</p><a className="button primary-cta" href={'#project/'+encodeURIComponent(repo)}>Go to the project →</a></section>}
    {rows.map(run=><article className="surface row" key={run.key}><div><p className="eyebrow">{run.kind}</p><div style={{display:'flex',alignItems:'center',gap:'10px',margin:'4px 0'}}><StatusBadge status={run.status}/><strong>{new Date(run.date).toLocaleString(undefined,{dateStyle:'medium',timeStyle:'short'})}</strong></div>{run.total!==undefined?<p>{run.passed??0} of {run.total} tests passed{run.failed?` · ${run.failed} did not pass`:''}</p>:<p>Test counts were not recorded for this run.</p>}</div><a className="button secondary" href={run.href}>Open →</a></article>)}
  </div>
}
