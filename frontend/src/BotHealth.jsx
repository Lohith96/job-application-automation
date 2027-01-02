const COUNTS = [
  ["stuck", "Got stuck"],
  ["corrections", "Fixed by you in chat"],
  ["asked", "Stopped to ask you"],
];

export default function BotHealth({ health }) {
  const { jobs, recent, before } = health;
  return (
    <section className="card stack" aria-labelledby="bot-health-title">
      <h3 id="bot-health-title">How often the bot needed help</h3>
      {!jobs.length ? (
        <p className="muted">Counting starts with your next application.</p>
      ) : (
        <>
          <p className="muted">
            Average per application over your last {Math.min(jobs.length, 10)}. Lower is better. Counted on this computer.
          </p>
          <div className="bot-health">
            {COUNTS.map(([key, label]) => (
              <div key={key}>
                <strong>{recent[key]}</strong>
                <span>{label}</span>
                {before && <span className="muted">{before[key]} in the {jobs.length - 10} before</span>}
              </div>
            ))}
          </div>
          <details>
            <summary>Each application</summary>
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>Company</th>
                    <th>Role</th>
                    {COUNTS.map(([key, label]) => <th key={key}>{label}</th>)}
                    <th>Submitted</th>
                  </tr>
                </thead>
                <tbody>
                  {jobs.map((job) => (
                    <tr key={job.job_id}>
                      <td>{job.company}</td>
                      <td>{job.role}</td>
                      {COUNTS.map(([key]) => <td key={key}>{job[key]}</td>)}
                      <td>{job.submitted ? "Yes" : "No"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </details>
        </>
      )}
    </section>
  );
}
