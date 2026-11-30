/** Turn technical failures into what happened and what to do; the original text stays available. */
const RULES:{match:RegExp;title:string;action:string}[]=[
  {match:/company model|model server|could not be reached.*model|retry shortly/i,title:'The AI server is not answering right now.',action:'Nothing was lost. Try again in a minute; if it keeps happening, ask IT to check the company AI server.'},
  {match:/could not reach the local tracefold service/i,title:'Tracefold itself is not running.',action:'Start it again with npm start, then retry. Your saved work is safe.'},
  {match:/dependency installation failed|could not install packages|pip/i,title:"Some of the project's libraries could not be installed.",action:'Check the library names and versions in requirements.txt or pyproject.toml, and that this computer can reach the package index.'},
  {match:/python \d+\.\d+ is not installed/i,title:'The Python version this project asks for is not installed here.',action:'Install that Python version, or change the version in Environment & runs.'},
  {match:/no module produced a valid test file|did not return a valid test file/i,title:'The AI could not write usable tests for these files.',action:'Try again, choose fewer files, or pick another model in “Writes tests”.'},
  {match:/already running for this profile|operation is already running/i,title:'This project is busy with another task.',action:'Wait until it finishes (its progress is shown on the project page), then try again.'},
  {match:/exceeds the evidence limit|payload is invalid/i,title:"The test output is larger than Tracefold can store in one run.",action:'Run a smaller part of the tests, or ask the Tracefold maintainer to raise the evidence limit.'},
  {match:/no tests were collected/i,title:'No tests were found to run.',action:'Generate tests first, or check that the project keeps its tests in files named test_*.py.'},
  {match:/collected cases and execution evidence do not reconcile|inventories differ/i,title:'The test run was incomplete, so the result is not trusted.',action:'Run it again. If it repeats, a test may be stopping the run (for example by exiting the process).'},
  {match:/stopped at your request/i,title:'Stopped.',action:'You stopped this operation. Start it again whenever you like.'},
  {match:/interrupted by a restart|restarted before this job finished/i,title:'Tracefold restarted while this was running.',action:'Start it again. Results saved before the restart are unchanged.'},
  {match:/local project directory not found|directory does not exist/i,title:'That folder could not be found.',action:'Check the path (for example E:\\Projects\\MyApp) and that this computer can open it.'},
  {match:/prepare the environment|prepare a supported environment|environment .*does not match|no longer exists. prepare/i,title:'The project environment needs to be prepared again.',action:'On the project page click “Start: generate tests”; the environment is rebuilt automatically.'},
  {match:/source identity changed|cached snapshot content changed/i,title:'The project files changed since this test setup was made.',action:'Go back to the project page and click “Generate new tests” to use the current files. Earlier results are kept.'},
  {match:/measure test strength for this exact suite first/i,title:'Measure protection first.',action:'Click “Measure protection”, then “Add tests to close these gaps”.'},
]

export function explainError(message:string){
  const rule=RULES.find(r=>r.match.test(message))
  return rule?{title:rule.title,action:rule.action}:{title:'Something went wrong.',action:'Nothing saved was changed. Try again; if it repeats, share the details below with the Tracefold maintainer.'}
}

export function ErrorNotice({message}:{message:string}){
  if(!message)return null
  const {title,action}=explainError(message)
  return <div className="error recovery-box" role="alert">
    <p style={{margin:0}}><strong>{title}</strong> {action}</p>
    <details style={{marginTop:'6px'}}><summary style={{cursor:'pointer',fontSize:'13px'}}>Technical details</summary>
      <pre style={{whiteSpace:'pre-wrap',wordBreak:'break-word',fontSize:'12px',margin:'6px 0 0'}}>{message}</pre></details>
  </div>
}
