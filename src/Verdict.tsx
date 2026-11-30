export type FailureVerdict={test:string;path?:string;verdict:'code_bug'|'wrong_expectation'|'unclear';confidence:'high'|'medium'|'low';explanation:string}

const LABELS:Record<FailureVerdict['verdict'],{text:string;color:string;background:string}>={
  code_bug:{text:'Likely a bug in your code',color:'#991b1b',background:'rgba(153,27,27,0.08)'},
  wrong_expectation:{text:'Likely a wrong test expectation',color:'#92400e',background:'rgba(180,83,9,0.1)'},
  unclear:{text:'Needs your judgement',color:'#334155',background:'rgba(100,116,139,0.12)'},
}

/** AI assessment of one failing test. Advisory only: it is not execution evidence. */
export function VerdictNote({verdict}:{verdict:Pick<FailureVerdict,'verdict'|'confidence'|'explanation'>}){
  const label=LABELS[verdict.verdict]||LABELS.unclear
  return <div className="verdict-note" style={{background:label.background,borderRadius:'6px',padding:'8px 10px',margin:'6px 0'}}>
    <strong style={{color:label.color}}>{label.text}</strong>
    <span className="muted" style={{fontSize:'12px'}}> · AI assessment, {verdict.confidence} confidence</span>
    <p style={{margin:'4px 0 0'}}>{verdict.explanation}</p>
  </div>
}
