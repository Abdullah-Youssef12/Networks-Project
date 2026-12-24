import {useLive} from "../live/store";
import {STEPS} from "../model/demo";

export function Demo({step, setStep, openBoard, close}:
  {step: number; setStep: (step: number) => void; openBoard: () => void; close: () => void}) {
  const {snapshot, seen} = useLive();
  const current = STEPS[step];
  return (
    <section className="demo" aria-label="Guided demo">
      <ol>
        {STEPS.map((s, i) => (
          <li key={s.title}>
            <button type="button" aria-current={i === step ? "step" : undefined} data-done={s.done(seen)} onClick={() => setStep(i)}
              aria-label={"Step " + (i + 1) + ", " + s.title + (s.done(seen) ? ", proven" : "")}>{s.done(seen) ? "✓" : i + 1}</button>
          </li>
        ))}
      </ol>
      <h2>{current.title}</h2>
      <p>{current.todo}</p>
      <p className="evidence" data-done={current.done(seen)} role="status">
        {current.done(seen) ? "✓ " : ""}{snapshot ? current.evidence(seen, snapshot) : "Waiting for the gateway"}</p>
      <div className="buttons">
        <button type="button" disabled={step === 0} onClick={() => setStep(step - 1)}>Back</button>
        <button type="button" className="primary" disabled={step === STEPS.length - 1} onClick={() => setStep(step + 1)}>Next</button>
        {current.panel && <button type="button" onClick={openBoard}>Open Board B</button>}
        <button type="button" onClick={close}>End demo</button>
      </div>
    </section>
  );
}
