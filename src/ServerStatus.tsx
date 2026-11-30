import {useEffect,useState} from 'react'
import {api} from './api'

/** Whether the company AI server can be reached right now, checked every minute. */
export function ServerStatus(){
  const [state,setState]=useState<'checking'|'ready'|'down'>('checking')
  const [detail,setDetail]=useState('')
  useEffect(()=>{
    let active=true
    const check=()=>api<{reachable:boolean;server:string;selected:{test_model:string}}>('settings/models')
      .then(s=>{if(!active)return;setState(s.reachable?'ready':'down');setDetail(s.reachable?`${s.selected.test_model} · ${s.server}`:`No answer from ${s.server}`)})
      .catch(()=>{if(active){setState('down');setDetail('Tracefold service not reachable')}})
    void check()
    const timer=setInterval(check,60000)
    return()=>{active=false;clearInterval(timer)}
  },[])
  const text=state==='ready'?'AI server ready':state==='down'?'AI server not answering':'Checking AI server…'
  const color=state==='ready'?'#86efac':state==='down'?'#fca5a5':'#cbd5e1'
  return <span className="workspace" title={detail} role="status" style={{display:'inline-flex',alignItems:'center',gap:'6px',textTransform:'none',letterSpacing:0}}>
    <span aria-hidden="true" style={{width:8,height:8,borderRadius:'50%',background:color,display:'inline-block'}}/>{text}
  </span>
}
