import {useEffect,useState} from 'react'
import {api} from './api'

type ModelInfo={name:string;parameters?:string}
type Roles={test_model:string;review_model:string;triage_model:string}
type ModelSettings={server:string;reachable:boolean;error:string|null;available:ModelInfo[];selected:Roles;defaults:Roles}

const ROLES:{key:keyof Roles;label:string;help:string}[]=[
  {key:'test_model',label:'Writes tests',help:'Generates and repairs draft tests and PR reviews.'},
  {key:'triage_model',label:'Judges failures',help:'Decides whether a failure is a code bug or a wrong expectation. A different model than the writer gives an independent opinion.'},
]

/** Company models used by the workspace. Choices are saved for everyone using this Tracefold instance. */
export function ModelSelector(){
  const [settings,setSettings]=useState<ModelSettings>()
  const [saving,setSaving]=useState(false)
  const [error,setError]=useState('')
  useEffect(()=>{api<ModelSettings>('settings/models').then(setSettings).catch(e=>setError(e instanceof Error?e.message:String(e)))},[])
  if(error&&!settings)return <span className="muted" style={{fontSize:'12px'}}>Model settings unavailable</span>
  if(!settings)return null
  const chat=(settings.available||[]).filter(m=>!/embed|bge|ocr|translate/i.test(m.name))
  async function choose(role:keyof Roles,name:string){
    setSaving(true);setError('')
    const body=role==='test_model'?{test_model:name,review_model:name}:{[role]:name}
    try{const res=await api<{selected:Roles}>('settings/models',body,'PUT');setSettings(s=>s&&{...s,selected:res.selected})}
    catch(e){setError(e instanceof Error?e.message:String(e))}
    finally{setSaving(false)}
  }
  if(!settings.reachable)return <span className="error" style={{fontSize:'12px'}} title={settings.server}>Company model server unreachable</span>
  return <div style={{display:'flex',gap:'14px',flexWrap:'wrap',fontSize:'13px'}} title={settings.server}>
    {ROLES.map(role=><label key={role.key} style={{display:'flex',alignItems:'center',gap:'6px'}} title={role.help}>
      <span className="muted">{role.label}</span>
      <select value={settings.selected[role.key]} disabled={saving} onChange={e=>void choose(role.key,e.target.value)}>
        {!chat.some(m=>m.name===settings.selected[role.key])&&<option value={settings.selected[role.key]}>{settings.selected[role.key]} (not installed)</option>}
        {chat.map(m=><option key={m.name} value={m.name}>{m.name}{m.name===settings.defaults[role.key]?' · recommended':''}{m.parameters?' · '+m.parameters:''}</option>)}
      </select>
    </label>)}
    {error&&<span className="error" role="alert">{error}</span>}
  </div>
}
