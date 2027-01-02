import { useEffect, useState } from "react";
import { api } from "./api.js";

export default function Lessons() {
  const [lessons, setLessons] = useState(null);
  const [taught, setTaught] = useState([]);
  const [asking, setAsking] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    api.lessons().then((data) => {
      setLessons(Array.isArray(data?.lessons) ? data.lessons : null);
      setTaught(Array.isArray(data?.taught) ? data.taught : []);
    }).catch(() => setLessons(null));
  }, []);

  async function forget(id) {
    setError("");
    setAsking(false);
    try {
      setLessons((await api.forgetLesson(id)).lessons);
    } catch (problem) {
      setError(problem.message);
    }
  }

  if (!lessons) return null;
  return (
    <section className="card stack" aria-labelledby="lessons-title">
      <h3 id="lessons-title">What the bot has learned</h3>
      <p className="muted">
        {lessons.length
          ? "It checks these before it tries anything. They stay on this computer and never hold your answers."
          : "Nothing yet. It saves a lesson when something fails, or when you correct it."}
      </p>
      {error && <p role="alert">{error}</p>}
      {lessons.length > 0 && (
        <>
          <ul className="lessons">
            {lessons.map((lesson) => (
              <li key={lesson.id}>
                <div>
                  <span>{lesson.text}</span>
                  <small className="muted">
                    {lesson.where} · {lesson.at}{lesson.worked > 0 && ` · worked ${lesson.worked} ${lesson.worked === 1 ? "time" : "times"}`}
                  </small>
                </div>
                <button className="btn secondary" aria-label={`Forget: ${lesson.text}`} onClick={() => forget(lesson.id)}>Forget</button>
              </li>
            ))}
          </ul>
          <div className="row">
            {asking ? (
              <>
                <span>Forget all {lessons.length}? This can’t be undone.</span>
                <button className="btn" onClick={() => forget("")}>Forget all</button>
                <button className="btn secondary" onClick={() => setAsking(false)}>Keep them</button>
              </>
            ) : (
              <button className="btn secondary" onClick={() => setAsking(true)}>Forget all…</button>
            )}
          </div>
        </>
      )}
      {taught.length > 0 && (
        <details>
          <summary>{taught.length} rules its AI follows on every application</summary>
          <ul className="lessons">
            {taught.map((rule) => <li key={rule}>{rule}</li>)}
          </ul>
        </details>
      )}
    </section>
  );
}
