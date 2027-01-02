import { useEffect, useState } from "react";
import { api } from "./api.js";
import { readAnswer } from "./readAnswer.js";

export default function AnswerSteps({state, answers, setAnswers, onDone, busy, questionRef, explain}) {
  const [index, setIndex] = useState(0);
  const [remember, setRemember] = useState(true);
  const [error, setError] = useState("");
  const [sending, setSending] = useState(false);
  const questions = state.questions;
  const reviewing = index >= questions.length;
  const label = questions[index];
  const field = state.question_fields?.find(f => f.question === label) || {};
  const options = field.options || [];
  const value = answers[label];
  const many = field.kind === "checkboxes";
  const picked = many && value ? value.split("; ") : [];
  const slider = field.input_type === "range" ? (field.format || "").split(" to ") : null;
  const valid = q => answers[q] === null || Boolean(answers[q]?.trim());
  const disabled = sending || busy;

  function change(answer) {
    setAnswers(old => ({...old, [label]: answer}));
    setError("");
  }

  useEffect(() => {
    questionRef.current = text => {
      if (disabled) return false;
      if (reviewing) {
        const reply = readAnswer(text, {});
        if (reply.type === "back") setIndex(questions.length - 1);
        else if (reply.type === "next") submit();
        else return false;
        return true;
      }
      const reply = readAnswer(text, field);
      if (reply.type === "why") {
        explain(field.reason || (field.required
          ? "The employer requires an answer, and I couldn’t verify one from your saved information."
          : "I couldn’t verify this answer. You can skip this optional question."));
        return true;
      }
      if (reply.type === "back") {
        if (index > 0) setIndex(index - 1);
        else explain("This is the first question.");
        return true;
      }
      if (reply.type === "next") {
        if (valid(label)) setIndex(index + 1);
        else explain("Answer this question first" + (field.required ? "." : ", or type “skip”."));
        return true;
      }
      if (reply.type === "skip-all") {
        const left = questions.slice(index).filter(q => !answers[q]);
        const needed = left.filter(q => state.question_fields?.find(f => f.question === q)?.required);
        setAnswers(old => ({...old, ...Object.fromEntries(left.filter(q => !needed.includes(q)).map(q => [q, null]))}));
        setIndex(needed.length ? questions.indexOf(needed[0]) : questions.length);
        explain(needed.length ? "Skipped the optional questions. The employer requires the rest." : "Skipped the remaining questions. Check your answers.");
        return true;
      }
      if (reply.type === "skip") {
        if (field.required) {
          explain("The employer requires this answer before continuing.");
          return true;
        }
        change(null);
      } else if (reply.type === "answer") {
        change(reply.value);
        explain("“" + label.slice(0, 80) + "” → " + reply.value + ". Type “back” to change it.");
      } else if (reply.type === "unclear") {
        explain(reply.text);
        return true;
      } else return false;
      setIndex(index + 1);
      return true;
    };
    return () => { questionRef.current = null; };
  });

  async function submit() {
    setSending(true);
    setError("");
    try {
      const skipped = questions.filter(q => answers[q] === null);
      const values = Object.fromEntries(questions.filter(q => answers[q] !== null).map(q => [q, answers[q].trim()]));
      const next = await api.submitApplyAnswers(values, skipped, state.question_id, remember);
      onDone(next, questions.length);
    } catch (err) {
      setError(err.message);
    } finally {
      setSending(false);
    }
  }

  return <section className="answer-steps stack" aria-label="Application questions">
    <small aria-live="polite">{reviewing ? "Check your answers" : "Question " + (index + 1) + " of " + questions.length}</small>
    {!reviewing ? <>
      <strong>{label}</strong>
      <small className="muted">{field.required ? "Required" : "Optional"}{field.format ? " · " + field.format : ""}</small>
      {field.reason && <p className="question-reason">{field.reason}</p>}
      {value === null ? <span>Skipped for this application</span> : many ?
        <div className="answer-choices" role="group" aria-label={label}>{options.map(o =>
          <label className="choice" key={o}><input type="checkbox" checked={picked.includes(o)}
            onChange={e => change(options.filter(x => x === o ? e.target.checked : picked.includes(x)).join("; "))}/> {o}</label>
        )}</div> : slider ?
          <input type="number" min={slider[0]} max={slider[1]} aria-label={label} value={value || ""} onChange={e => change(e.target.value)}/> : options.length > 8 ?
        <select aria-label={label} value={value || ""} onChange={e => change(e.target.value)}>
          <option value="">Choose an answer</option>
          {options.map(o => <option key={o}>{o}</option>)}
        </select> : options.length ?
        <div className="answer-choices">{options.map(o =>
          <button type="button" key={o} aria-pressed={value === o} className={"btn " + (value === o ? "teal" : "secondary")} onClick={() => change(o)}>{o}</button>
        )}</div> : field.input_type === "date" ?
          <input type="date" aria-label={label} value={value || ""} onChange={e => change(e.target.value)}/> :
          <textarea key={label} aria-label={label} placeholder={field.placeholder || "Type your answer"} value={value || ""} onChange={e => change(e.target.value)}/>}
      <div className="row">
        {index > 0 && <button className="btn secondary" onClick={() => setIndex(index - 1)}>Back</button>}
        {!field.required && <button className="btn secondary" onClick={() => change(value === null ? "" : null)}>{value === null ? "Undo skip" : "Skip"}</button>}
        <button className="btn teal" disabled={disabled || !valid(label)} onClick={() => setIndex(index + 1)}>
          {index + 1 === questions.length ? "Review answers" : "Next question"}
        </button>
      </div>
    </> : <>
      <div className="answer-summary stack">{questions.map((q,i) =>
        <button key={q} disabled={disabled} onClick={() => setIndex(i)}><small>{q}</small><strong>{answers[q] ?? "Skipped"}</strong> · Edit</button>
      )}</div>
      <label className="choice"><input type="checkbox" checked={remember} onChange={e => setRemember(e.target.checked)}/> Remember these answers for future applications</label>
      <button className="btn teal" disabled={disabled || !questions.every(valid)} onClick={submit}>{sending ? "Continuing…" : "Apply answers and continue"}</button>
    </>}
    {error && <p role="alert">{error}</p>}
  </section>;
}
