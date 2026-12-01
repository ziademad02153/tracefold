import {useState} from 'react'
import {api} from './api'
import {ErrorNotice} from './ErrorNotice'

/** Adds the bundled demo project and opens it; the project page starts generating automatically. */
export async function startDemo(){
  const project=await api<{name:string}>('projects/demo',{},'POST')
  try{sessionStorage.setItem('tracefold:autostart',project.name)}catch{/* storage unavailable: the user clicks Start */}
  location.hash='#project/'+encodeURIComponent(project.name)
}

/** First visit: what Tracefold does, in three steps, and the two ways to begin. */
export function Welcome(){
  const [busy,setBusy]=useState(false),[error,setError]=useState('')
  return <section className="surface welcome">
    <p className="eyebrow">Welcome to Tracefold</p>
    <h2>Find out what works in your project, and what is broken</h2>
    <p>You do not need to write tests or read code. Tracefold reads your project, writes tests for it, runs them, and tells you in plain language what does not work and how to fix it.</p>
    <ol className="step-list">
      <li><strong>Add your project</strong>A folder on this computer or a GitHub link.</li>
      <li><strong>Check the behaviours</strong>Each test is one sentence: is that how it should work?</li>
      <li><strong>Get the problems</strong>A clear list, with a fix request you can paste into any AI coding assistant.</li>
    </ol>
    <div className="action-group" style={{display:'flex',gap:'10px',flexWrap:'wrap'}}>
      <a className="button primary-cta" href="#connect">Add your project</a>
      <button className="button secondary" disabled={busy} onClick={()=>{setBusy(true);setError('');void startDemo().catch(e=>{setError(e instanceof Error?e.message:String(e));setBusy(false)})}}>{busy?'Opening the demo…':'Try the demo project first'}</button>
    </div>
    <p className="field-help" style={{marginTop:'10px'}}>The demo is a small oven controller with one hidden bug. It takes a few minutes and shows the whole journey.</p>
    <ErrorNotice message={error}/>
  </section>
}
