import {api} from './api'

export type JobProgressInfo={stage?:string;message?:string;current?:number;total?:number}
export type Job<T=unknown>={id:string;kind:string;subject:string;repo:string;state:'queued'|'running'|'succeeded'|'failed'|'interrupted'|'cancelled';
  label:string;created_at:string;started_at?:string;finished_at?:string;progress?:JobProgressInfo;result?:T;error?:string}

const sleep=(ms:number)=>new Promise(resolve=>setTimeout(resolve,ms))

/** Follow a background job until it finishes. Survives slow operations; the server keeps working if the page closes. */
export async function waitForJob<T>(job:Job<T>,onUpdate?:(job:Job<T>)=>void):Promise<T>{
  let current=job
  let failures=0
  while(current.state==='queued'||current.state==='running'){
    onUpdate?.(current)
    await sleep(1500)
    try{current=await api<Job<T>>('executions/jobs/'+current.id);failures=0}
    catch(error){if(++failures>=5)throw error}
  }
  onUpdate?.(current)
  if(typeof Notification!=='undefined'&&Notification.permission==='granted'&&document.hidden){
    // Let people who left the tab know the long operation has finished.
    new Notification('Tracefold',{body:current.state==='succeeded'?`${current.label}: finished.`:`${current.label}: ${current.error||'did not finish.'}`})
  }
  if(current.state!=='succeeded')throw new Error(current.error||'The operation did not finish.')
  return current.result as T
}

/** Start a server-side job and wait for its result. */
export async function runJob<T>(path:string,body:object,onUpdate?:(job:Job<T>)=>void):Promise<T>{
  const job=await api<Job<T>>(path,body,'POST')
  return waitForJob(job,onUpdate)
}
