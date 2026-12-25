import {useEffect,useState} from 'react'
import {api} from './api'
import type {Job} from './jobs'

function remaining(job:Job,now:number){
  const p=job.progress||{}
  if(!job.started_at||!p.total||!p.current)return undefined
  const elapsed=(now-new Date(job.started_at).getTime())/1000
  const left=elapsed/p.current*(p.total-p.current)
  if(!isFinite(left)||left<=0)return undefined
  return left<90?'Less than 2 minutes left':`About ${Math.round(left/60)} minutes left`
}

/** Live status of a background operation: what is happening, how long is left, and a way to stop it. */
export function JobProgress({job}:{job?:Job}){
  const [now,setNow]=useState(Date.now())
  const [stopping,setStopping]=useState(false)
  const [notify,setNotify]=useState(typeof Notification!=='undefined'&&Notification.permission==='granted')
  useEffect(()=>{const t=setInterval(()=>setNow(Date.now()),5000);return()=>clearInterval(t)},[])
  useEffect(()=>{setStopping(false)},[job?.id])
  if(!job)return null
  const p=job.progress||{}
  const fraction=p.total?Math.min(1,(p.current??0)/p.total):undefined
  const eta=remaining(job,now)
  return <div className="job-progress" role="status" aria-live="polite" style={{border:'1px solid var(--border)',padding:'14px 16px',margin:'12px 0'}}>
    <div style={{display:'flex',justifyContent:'space-between',gap:'12px',flexWrap:'wrap',alignItems:'center'}}>
      <strong style={{color:'var(--ink)'}}>{job.label}</strong>
      <span className="muted" style={{fontSize:'13px'}}>{job.state==='queued'?'Waiting to start':[p.total?`${Math.min(p.current??0,p.total)} of ${p.total}`:'',eta].filter(Boolean).join(' · ')||'Working'}</span>
    </div>
    <p style={{margin:'6px 0 8px'}}>{p.message||'Starting…'}</p>
    <div aria-hidden="true" style={{height:'8px',borderRadius:'999px',background:'#fff',overflow:'hidden'}}>
      <div style={{height:'100%',width:fraction===undefined?'35%':`${Math.max(4,fraction*100)}%`,background:'var(--accent)',borderRadius:'999px',transition:'width .4s',
        animation:fraction===undefined?'tracefold-indeterminate 1.4s ease-in-out infinite':undefined}}/>
    </div>
    <div style={{display:'flex',justifyContent:'space-between',alignItems:'center',gap:'10px',flexWrap:'wrap',marginTop:'10px'}}>
      <p className="field-help" style={{margin:0,fontSize:'13px'}}>You can close this page; the work continues and the result is saved.</p>
      <div className="action-group" style={{display:'flex',gap:'8px',alignItems:'center'}}>
        {typeof Notification!=='undefined'&&!notify&&Notification.permission!=='denied'&&<button className="button secondary" style={{padding:'6px 14px',fontSize:'13px'}}
          onClick={()=>void Notification.requestPermission().then(r=>setNotify(r==='granted'))}>Notify me when it is done</button>}
        {notify&&<span className="muted" style={{fontSize:'13px'}}>You will be notified when it is done.</span>}
        <button className="button secondary" style={{padding:'6px 14px',fontSize:'13px'}} disabled={stopping||!(job.state==='queued'||job.state==='running')}
          onClick={()=>{if(window.confirm(job.kind==='pipeline'?'Stop this check? Files that are already finished are kept and used next time.':'Stop this operation? Nothing from this run will be saved.')){setStopping(true);void api('executions/jobs/'+job.id+'/cancel',{},'POST')}}}>{stopping?'Stopping…':'Stop'}</button>
      </div>
    </div>
  </div>
}
