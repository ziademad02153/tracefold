import {useEffect,useState} from 'react'
import {api} from './api'
import {ErrorNotice} from './ErrorNotice'

type Image={path:string;chip:string}
type Report={started:boolean;chip:string;board:string;device_seconds:number;real_seconds:number;serial:Record<string,string>;problems:string[];missing_peripherals:string[];limits:string[]}

/** Runs the finished firmware (.elf) of a project folder on a simulated chip and shows what the device said. */
export function VirtualBoard({repo}:{repo:string}){
  const [images,setImages]=useState<Image[]>()
  const [image,setImage]=useState('')
  const [chip,setChip]=useState('')
  const [seconds,setSeconds]=useState(4)
  const [busy,setBusy]=useState(false)
  const [error,setError]=useState('')
  const [report,setReport]=useState<Report>()
  useEffect(()=>{
    let active=true
    api<{images:Image[]}>('board?repo='+encodeURIComponent(repo)).then(r=>{if(!active)return;setImages(r.images);if(r.images[0]){setImage(r.images[0].path);setChip(r.images[0].chip)}}).catch(()=>{if(active)setImages([])})
    return()=>{active=false}
  },[repo])
  if(!images)return null
  async function run(){
    setBusy(true);setError('');setReport(undefined)
    try{setReport(await api<Report>('board',{repo,image,chip:chip.trim(),seconds}))}catch(e){setError(e instanceof Error?e.message:String(e))}finally{setBusy(false)}
  }
  return <section className="surface" aria-labelledby="board-title">
    <p className="eyebrow">Virtual board</p><h2 id="board-title">Run the whole program without a board</h2>
    <p>Starts your finished firmware on a simulated chip and shows whether it starts, what it writes to its serial port, and whether it crashes.</p>
    {!images.length?<p className="notice">No finished program (.elf or .axf) for an ARM chip was found in this folder. Build the project in your IDE first, then open this page again.</p>:<>
      <div className="form-columns">
        <div><label htmlFor="board-image">Program file</label><select id="board-image" value={image} disabled={busy} onChange={e=>{setImage(e.target.value);setChip(images.find(i=>i.path===e.target.value)?.chip||'')}}>{images.map(i=><option key={i.path}>{i.path}</option>)}</select></div>
        <div><label htmlFor="board-chip">Chip</label><input id="board-chip" value={chip} disabled={busy} placeholder="For example STM32F407" onChange={e=>setChip(e.target.value)}/></div>
        <div><label htmlFor="board-seconds">Device time (seconds)</label><input id="board-seconds" type="number" min={1} max={30} value={seconds} disabled={busy} onChange={e=>setSeconds(Math.max(1,Math.min(30,Number(e.target.value)||4)))}/></div>
      </div>
      <button className="button" disabled={busy||!chip.trim()} onClick={()=>void run()}>{busy?'Running on the virtual board…':'Run on the virtual board'}</button></>}
    {error&&<ErrorNotice message={error}/>}
    {report&&<div role="status">
      <h3>{report.started?'The program started and kept running':'The program did not run properly'}</h3>
      <p>{report.device_seconds} seconds of device time on a virtual {report.chip}, in {Math.round(report.real_seconds)} seconds.</p>
      {report.problems.map(p=><p key={p} className="notice">{p}</p>)}
      {Object.entries(report.serial).map(([port,text])=><details key={port} open><summary>What the device wrote to {port}</summary><pre className="log">{text}</pre></details>)}
      {!Object.keys(report.serial).length&&<p>The device wrote nothing to its serial ports.</p>}
      <details><summary>What this does not show</summary><ul>{report.limits.map(l=><li key={l}>{l}</li>)}{report.missing_peripherals.length>0&&<li>The program used {report.missing_peripherals.length} register address(es) the virtual board does not have.</li>}</ul></details>
    </div>}
  </section>
}
