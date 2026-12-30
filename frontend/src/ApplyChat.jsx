import { useEffect, useRef, useState } from "react";
import { api } from "./api.js";

export default function ApplyChat({ state, provider, onUpdate }) {
  const [open, setOpen] = useState(false);
  const [messages, setMessages] = useState([]);
  const [draft, setDraft] = useState("");
  const [preview, setPreview] = useState(null);
  const [remember, setRemember] = useState(false);
  const [pending, setPending] = useState(false);
  const log = useRef(null);
  const paused = state.status === "paused";
  const auth = paused && !["manual", "chat", "wizard"].includes(state.wall);
  const active = !["idle", "stopped", "applied"].includes(state.status);
  const commands = auth ? ["Recheck sign-in"] : (state.wall === "wizard" || state.status === "review")
    ? ["Show fields", "What is missing?", "Next"] : ["Show fields", "What is missing?"];
  useEffect(() => {
    if (log.current) log.current.scrollTop = log.current.scrollHeight;
  }, [messages, open]);

  async function send(message, token = "") {
    if (pending || !active || (!message && !token)) return;
    setPending(true);
    setPreview(null);
    setDraft("");
    setMessages(prev => [...prev, { user: true, text: message || "Apply correction" }]);
    try {
      const result = await api.applyChat({ session_id: state.session_id, message, token, remember });
      onUpdate(result);
      setMessages(prev => [...prev, { text: result.reply }]);
      setPreview(result.preview || null);
    } catch (error) {
      setMessages(prev => [...prev, { text: error.message }]);
    } finally {
      setRemember(false);
      setPending(false);
    }
  }

  if (!open) return (
    <button className="btn chat-launch" onClick={() => setOpen(true)}>
      {paused ? "Automation paused · Open chat" : "Ask application assistant"}
    </button>
  );
  return (
    <section className="card stack application-chat" aria-label="Application assistant">
      <div className="row">
        <strong>Application assistant</strong>
        <button className="btn secondary" onClick={() => setOpen(false)}>Minimize</button>
      </div>
      <small className="muted">Job {state.job_id} · {state.status} · {provider?.endsWith("_api") ? "AI + local commands" : "Local commands"}</small>
      <div className="chat-log" role="log" ref={log}>
        <p>{auth ? "Finished signing in? Type “continue” to recheck the browser. Keep passwords and codes out of chat." : "Ask me to check the form, correct a field or click Next. On Workday, type “Fix my information” or “Fix work experience” to recheck saved details. Only you can approve submission."}</p>
        {messages.map((item, i) => <p key={i} className={item.user ? "chat-you" : ""}>{item.text}</p>)}
        {pending && <p>Waiting for the application browser…</p>}
      </div>
      {preview && active && !auth && (
        <div className="stack chat-preview">
          <strong>{preview.label}</strong>
          <div>{preview.before || "(empty)"} → <b>{preview.value}</b></div>
          <label className="choice"><input type="checkbox" checked={remember} onChange={e => setRemember(e.target.checked)} />Remember for future applications</label>
          <div className="row">
            <button className="btn teal" onClick={() => send("", preview.token)}>Apply correction</button>
            <button className="btn secondary" onClick={() => {setPreview(null); setRemember(false);}}>Discard</button>
          </div>
        </div>
      )}
      {!active ? <small>{state.message}</small> : (!preview || auth) && (
        <>
          <div className="row">
            {commands.map(text => <button key={text} className="btn secondary" disabled={pending} onClick={() => send(text)}>{text}</button>)}
          </div>
          <form className="row" onSubmit={e => {e.preventDefault(); send(draft.trim());}}>
            <input aria-label="Correction request" placeholder={auth ? "I signed in, continue" : "Set city to Philadelphia"} value={draft} maxLength={1500} onChange={e => setDraft(e.target.value)} />
            <button className="btn" disabled={pending || !draft.trim()}>Send</button>
          </form>
          {provider?.endsWith("_api") && <small className="muted">AI requests share your message, field labels and options with {provider}. Keep credentials out of chat.</small>}
          {paused && !auth && <button className="btn secondary" disabled={pending} onClick={async () => {
            try { onUpdate({state: await api.applyResume()}); }
            catch (error) { setMessages(prev => [...prev, {text: error.message}]); }
          }}>Resume automation</button>}
        </>
      )}
    </section>
  );
}
