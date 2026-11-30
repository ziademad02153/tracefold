import type {Job} from './jobs'

/** Live status of a background operation. */
export function JobProgress({job}:{job?:Job}){
  if(!job)return null
  const p=job.progress||{}
  const fraction=p.total?Math.min(1,(p.current??0)/p.total):undefined
  return <div className="job-progress" role="status" aria-live="polite" style={{border:'1px solid var(--border)',borderRadius:'8px',padding:'12px 14px',margin:'12px 0',background:'var(--surface-muted,var(--surface-2))'}}>
    <div style={{display:'flex',justifyContent:'space-between',gap:'12px',flexWrap:'wrap'}}>
      <strong>{job.label}</strong>
      <span className="muted" style={{fontSize:'12px'}}>{job.state==='queued'?'Waiting for a free worker':p.total?`${Math.min(p.current??0,p.total)} of ${p.total}`:'Working'}</span>
    </div>
    <p style={{margin:'6px 0 8px'}}>{p.message||'Starting…'}</p>
    <div aria-hidden="true" style={{height:'6px',borderRadius:'3px',background:'var(--border,var(--border))',overflow:'hidden'}}>
      <div style={{height:'100%',width:fraction===undefined?'35%':`${Math.max(4,fraction*100)}%`,background:'var(--accent)',transition:'width .4s',
        animation:fraction===undefined?'tracefold-indeterminate 1.4s ease-in-out infinite':undefined}}/>
    </div>
    <p className="field-help" style={{margin:'8px 0 0',fontSize:'12px'}}>You can leave this page; the work continues and the result is saved.</p>
  </div>
}
