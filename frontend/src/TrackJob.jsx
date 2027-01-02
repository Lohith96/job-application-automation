import { useState } from "react";
import { api } from "./api.js";

export default function TrackJob({ onJobs }) {
  const [link, setLink] = useState("");
  const [recruiter, setRecruiter] = useState(false);
  const [resume, setResume] = useState(true);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState("");

  async function add(event) {
    event.preventDefault();
    setBusy(true);
    setNote("");
    try {
      const result = await api.trackJob({ link: link.trim(), applied: true, note: [recruiter && "from a recruiter", resume && "default resume"].filter(Boolean).join(", ") });
      setNote(result.reply);
      onJobs(result.jobs);
      setLink("");
    } catch (error) {
      setNote(error.message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <form className="stack" onSubmit={add}>
      <label>
        Add a job you applied to yourself
        <input type="url" required placeholder="Paste the job link" value={link} onChange={(e) => setLink(e.target.value)} />
      </label>
      <div className="row">
        <label className="choice"><input type="checkbox" checked={recruiter} onChange={(e) => setRecruiter(e.target.checked)} />From a recruiter</label>
        <label className="choice"><input type="checkbox" checked={resume} onChange={(e) => setResume(e.target.checked)} />Used my default resume</label>
        <button className="btn" disabled={busy || !link.trim()}>{busy ? "Adding…" : "Add as applied"}</button>
      </div>
      {note && <p role="status">{note}</p>}
    </form>
  );
}
