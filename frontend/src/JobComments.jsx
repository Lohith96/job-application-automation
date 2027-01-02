import { useState } from "react";
import { api } from "./api.js";

export default function JobComments({ job, onSaved }) {
  const saved = job.comments || "";
  const [text, setText] = useState(saved);
  const [note, setNote] = useState("");
  const changed = text.trim() !== saved;

  async function save() {
    if (!changed) return;
    setNote("Saving…");
    try {
      const { comments } = await api.saveComments(job.job_id, text);
      onSaved(job.job_id, comments);
      setNote("Saved");
    } catch (error) {
      setNote(`Not saved. ${error.message}`);
    }
  }

  return (
    <div className="job-comments">
      <textarea aria-label={`Comments for ${job.role} at ${job.company}`} placeholder="Interview, rejection, follow-up…" rows={2} maxLength={5000}
        value={text} onChange={(e) => { setText(e.target.value); setNote(""); }} onBlur={save} />
      <small className="muted" role="status">{note || (changed ? "Click outside the box to save" : "")}</small>
    </div>
  );
}
