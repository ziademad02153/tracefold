/** First visit: what Tracefold does, in three steps. */
export function Welcome(){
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
    </div>
  </section>
}
