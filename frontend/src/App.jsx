import { useEffect, useMemo, useRef, useState } from "react";
import { api } from "./api.js";

const VIEWS = [
  ["fetch", "Fetch jobs"],
  ["review", "Review & tailor"],
  ["tracker", "Tracker"],
  ["settings", "Settings"],
];

function ResumePreview({ preview, diff, showDiff }) {
  const changes = useMemo(() => {
    const map = {};
    for (const slot of diff?.slots || []) map[slot.id] = slot;
    return map;
  }, [diff]);

  if (!preview?.paragraphs) return <p className="muted">No resume preview yet.</p>;
  return (
    <div>
      {preview.paragraphs.map((line) => {
        const change = line.slot_id ? changes[line.slot_id] : null;
        return (
          <div key={line.index}>
            <p className={`resume-line ${line.kind}${showDiff && change ? " changed" : ""}`}>
              {line.text}
            </p>
            {showDiff && change && (
              <p className="resume-line diff-before">Was: {change.before}</p>
            )}
          </div>
        );
      })}
    </div>
  );
}

export default function App() {
  const [view, setView] = useState("fetch");
  const [config, setConfig] = useState(null);
  const [profile, setProfile] = useState(null);
  const [providers, setProviders] = useState([]);
  const [resume, setResume] = useState({ loaded: false });
  const [jobs, setJobs] = useState([]);
  const [selectedId, setSelectedId] = useState(null);
  const [detail, setDetail] = useState(null);
  const [showDiff, setShowDiff] = useState(false);
  const [pastePrompt, setPastePrompt] = useState("");
  const [pasteJson, setPasteJson] = useState("");
  const [revision, setRevision] = useState("");
  const [applyState, setApplyState] = useState(null);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [includeFiltered, setIncludeFiltered] = useState(false);
  const [linkedin, setLinkedin] = useState({ signed_in: false, message: "LinkedIn is not signed in yet." });
  const [detailsPending, setDetailsPending] = useState(false);
  const resumePreviewRef = useRef(null);
  const [keys, setKeys] = useState({ openai: false, anthropic: false, xai: false });
  const [secrets, setSecrets] = useState({ openai_api_key: "", anthropic_api_key: "", xai_api_key: "" });

  const selected = jobs.find((j) => j.job_id === selectedId) || detail?.job;

  async function refresh() {
    const [cfg, prof, prov, res, jobList, li] = await Promise.all([
      api.config(),
      api.profile(),
      api.providers(),
      api.resume(),
      api.jobs(true),
      api.linkedinStatus(),
    ]);
    setConfig(cfg);
    setProfile(prof);
    setProviders(prov.providers || []);
    setKeys(prov.keys || { openai: false, anthropic: false, xai: false });
    setResume(res);
    setJobs(jobList.jobs || []);
    setLinkedin(li);
  }

  useEffect(() => {
    refresh().catch((err) => setError(err.message));
  }, []);

  useEffect(() => {
    if (!selectedId) return;
    api.job(selectedId).then(setDetail).catch((err) => setError(err.message));
  }, [selectedId, jobs]);

  useEffect(() => {
    if (!detailsPending) return;
    const timer = setInterval(() => {
      api.jobs(true).then((jobList) => setJobs(jobList.jobs || [])).catch(() => {});
      api.linkedinStatus()
        .then((state) => {
          setLinkedin(state);
          if ((state.message || "").includes("up to date") || (state.message || "").includes("paused")) {
            setDetailsPending(false);
          }
        })
        .catch(() => {});
    }, 1500);
    const stop = setTimeout(() => setDetailsPending(false), 120000);
    return () => {
      clearInterval(timer);
      clearTimeout(stop);
    };
  }, [detailsPending]);

  useEffect(() => {
    if (!busy.startsWith("Fetching")) return;
    const timer = setInterval(() => {
      api.linkedinStatus().then(setLinkedin).catch(() => {});
      api.jobs(true).then((jobList) => setJobs(jobList.jobs || [])).catch(() => {});
    }, 1000);
    return () => clearInterval(timer);
  }, [busy]);

  useEffect(() => {
    if (applyState?.status && !["applied", "error", "idle", "stopped"].includes(applyState.status)) {
      const timer = setInterval(() => {
        api.applyStatus().then(setApplyState).catch(() => {});
      }, 1000);
      return () => clearInterval(timer);
    }
  }, [applyState?.status]);

  async function run(label, fn) {
    setBusy(label);
    setError("");
    setNotice("");
    try {
      await fn();
      await refresh();
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy("");
    }
  }

  const visibleJobs = jobs.filter((job) => includeFiltered || !job.filtered_out);

  return (
    <div className="app">
      <aside className="sidebar">
        <div className="brand">
          Job Search Studio
          <span>Local tailoring desk</span>
        </div>
        <nav className="nav stack">
          {VIEWS.map(([id, label]) => (
            <button
              key={id}
              className={view === id ? "active" : ""}
              onClick={() => {
                setView(id);
                setNotice("");
                setError("");
              }}
            >
              {label}
            </button>
          ))}
        </nav>
        <div className="muted" style={{ marginTop: "auto", color: "#d7c4a3" }}>
          {resume.loaded ? `Resume: ${resume.name || "loaded"}` : "No resume uploaded"}
          <br />
          Provider: {config?.ai_provider || "paste"}
        </div>
      </aside>
      <main className="main">
        <div className="topbar">
          <div>
            <h1>{VIEWS.find((v) => v[0] === view)?.[1]}</h1>
            <div className="muted">
              {view === "fetch" && "Sign in to LinkedIn, fetch your Page 1 results, then score them against the uploaded resume."}
              {view === "review" && "Approve a JD, tailor the original .docx, keep it to one page, then apply."}
              {view === "tracker" && "Every stored job, JD snapshot, status, and saved resume path."}
              {view === "settings" && "Switch AI providers, output paths, dealbreakers, and application profile fields."}
            </div>
          </div>
          <label className="row topbar-upload" style={{ flexDirection: "row", alignItems: "center", gap: 8 }}>
            <span>Upload resume (.docx)</span>
            <input
              type="file"
              accept=".docx"
              onChange={(e) => {
                const file = e.target.files?.[0];
                if (!file) return;
                run("Uploading resume", async () => {
                  const result = await api.uploadResume(file);
                  setNotice(`Loaded ${result.name || file.name} (${result.pages} page, ${result.slot_count} slots)`);
                });
              }}
            />
          </label>
        </div>
        {error && <div className="banner error">{error}</div>}
        {notice && <div className="banner ok">{notice}</div>}
        {busy && <div className="banner">{busy}…</div>}

        {view === "fetch" && config && (
          <section className="stack">
            <div className="card stack">
              <div className="banner">
                Fetch uses your signed-in LinkedIn search, not the public guest results.
                {" "}
                {linkedin.signed_in ? "Signed in." : "Sign in when asked, then resume."}
                <div className="muted">{linkedin.message}</div>
                {linkedin.page_url && <div className="muted">LinkedIn window: {linkedin.page_url}</div>}
                <div className="muted">After sign-in, click Fetch Page 1. The LinkedIn window should leave the feed and open the job search.</div>
                <div className="muted">Fetch keeps the full-time filter and lists jobs in the same order as that LinkedIn search.</div>
              </div>
              <div className="row">
                <button
                  className="btn secondary"
                  disabled={!!busy}
                  onClick={() =>
                    run("Opening LinkedIn login", async () => {
                      const state = await api.linkedinLogin();
                      setLinkedin(state);
                      setNotice(state.message);
                    })
                  }
                >
                  Sign in to LinkedIn
                </button>
                <button
                  className="btn teal"
                  disabled={!!busy}
                  onClick={() =>
                    run("Checking LinkedIn login", async () => {
                      const state = await api.linkedinResume();
                      setLinkedin(state);
                      setNotice(state.message);
                    })
                  }
                >
                  Resume after login
                </button>
              </div>
              <div className="grid-2">
                <label>
                  Keywords
                  <input
                    value={config.keywords}
                    onChange={(e) => setConfig({ ...config, keywords: e.target.value })}
                  />
                </label>
                <label>
                  Location
                  <input
                    value={config.location}
                    onChange={(e) => setConfig({ ...config, location: e.target.value })}
                  />
                </label>
              </div>
              <div className="row">
                <label style={{ flexDirection: "row", alignItems: "center", gap: 8 }}>
                  <input
                    type="checkbox"
                    checked={config.time_filter === "7d"}
                    onChange={(e) =>
                      setConfig({ ...config, time_filter: e.target.checked ? "7d" : "24h" })
                    }
                  />
                  Past week (otherwise past 24 hours)
                </label>
                <label style={{ flexDirection: "row", alignItems: "center", gap: 8 }}>
                  <input
                    type="checkbox"
                    checked={includeFiltered}
                    onChange={(e) => setIncludeFiltered(e.target.checked)}
                  />
                  Show filtered postings
                </label>
                <button
                  className="btn"
                  disabled={!!busy}
                  onClick={() =>
                    run("Fetching LinkedIn jobs", async () => {
                      await api.saveConfig(config);
                      const result = await api.fetchJobs({
                        keywords: config.keywords,
                        location: config.location,
                        time_filter: config.time_filter,
                      });
                      setDetailsPending(Boolean(result.details_pending));
                      setNotice(
                        `Signed-in Page 1 returned ${result.page1_count} jobs; ${result.new_count} new after SQLite dedupe.`
                      );
                    })
                  }
                >
                  Fetch Page 1
                </button>
              </div>
            </div>
            <div className="card">
              {visibleJobs.length > 0 && !linkedin.signed_in && (
                <p className="muted">These cards are from an earlier public/guest fetch. Sign in and fetch again to load your LinkedIn results.</p>
              )}
              {jobs.length === 0 && <p className="muted">No jobs stored yet. Sign in to LinkedIn, then click Fetch Page 1. The LinkedIn window should open the job search, not stay on the feed.</p>}
              {jobs.length > 0 && visibleJobs.length === 0 && (
                <p className="muted">
                  {jobs.length} jobs were fetched, but every one is filtered. Check Show filtered postings to review them.
                </p>
              )}
              {visibleJobs.map((job) => (
                <div className="job" key={job.job_id}>
                  <div>
                    <strong>{job.role}</strong> · {job.company}
                    <div className="muted">
                      {job.location} · {job.status}
                      {job.url ? ` · ${job.job_id}` : ""}
                    </div>
                    <div>
                      {(job.filter_flags || []).map((flag) => (
                        <span className="badge bad" key={flag}>
                          {flag}
                        </span>
                      ))}
                      <span className={`badge ${job.filtered_out ? "bad" : "ok"}`}>
                        {job.filtered_out ? "filtered" : "eligible"}
                      </span>
                    </div>
                    <div className="muted">{(job.fit_reasons || []).slice(0, 2).join(" · ")}</div>
                  </div>
                  <div className="stack">
                    <div className="score">{job.fit_score}</div>
                    <button
                      className="btn secondary"
                      onClick={() => {
                        setSelectedId(job.job_id);
                        setView("review");
                      }}
                    >
                      Open
                    </button>
                  </div>
                </div>
              ))}
            </div>
          </section>
        )}

        {view === "review" && (
          <section className="stack">
            <div className="card row">
              <select
                value={selectedId || ""}
                onChange={(e) => setSelectedId(e.target.value)}
              >
                <option value="">Select a job</option>
                {jobs
                  .filter((j) => j.status !== "skipped")
                  .map((job) => (
                    <option key={job.job_id} value={job.job_id}>
                      {job.company} — {job.role} ({job.fit_score})
                    </option>
                  ))}
              </select>
              <button
                className="btn secondary"
                disabled={!selectedId || !!busy}
                onClick={() =>
                  run("Skipping job", async () => {
                    await api.skip(selectedId);
                    setSelectedId(null);
                    setDetail(null);
                  })
                }
              >
                Skip
              </button>
              <button
                className="btn"
                disabled={!selectedId || !!busy}
                onClick={() =>
                  run("Tailoring resume", async () => {
                    const result = await api.approveJd(selectedId);
                    if (result.mode === "paste") {
                      setPastePrompt(result.prompt);
                      setNotice("Copy the prompt into your AI chat, then paste the JSON back. If ChatGPT turns the prompt into Pasted text.txt, send: Follow the instructions in the attached text. Return only the JSON object.");
                    } else {
                      setPastePrompt("");
                      setNotice(`Tailored resume is ${result.result.pages} page.`);
                    }
                    setDetail(await api.job(selectedId));
                  })
                }
              >
                Approve JD
              </button>
              <button
                className="btn teal"
                disabled={!selectedId || !!busy}
                onClick={() =>
                  run("Saving approved resume", async () => {
                    const result = await api.approveResume(selectedId);
                    setNotice(`Saved ${result.saved_resume_path}`);
                  })
                }
              >
                Approve Resume
              </button>
              <button
                className="btn"
                disabled={!selectedId || !!busy}
                onClick={() =>
                  run("Starting apply workflow", async () => {
                    const state = await api.apply(selectedId, {});
                    setApplyState(state);
                  })
                }
              >
                Apply with AI
              </button>
              <label style={{ flexDirection: "row", alignItems: "center", gap: 8 }}>
                <input type="checkbox" checked={showDiff} onChange={(e) => setShowDiff(e.target.checked)} />
                Diff view
              </label>
            </div>

            {selected && (
              <div className="review">
                <div className="pane">
                  <h2>Job description</h2>
                  <div className="muted">
                    {selected.company} · {selected.location} · score {selected.fit_score}
                  </div>
                  <p>
                    {(selected.fit_reasons || []).map((reason) => (
                      <span className="badge" key={reason}>
                        {reason}
                      </span>
                    ))}
                  </p>
                  <div className="jd">{selected.jd_snapshot}</div>
                </div>
                <div className="pane" ref={resumePreviewRef}>
                  <h2>Resume preview</h2>
                  <ResumePreview
                    preview={detail?.tailored_resume || detail?.base_resume}
                    diff={detail?.job?.diff_json}
                    showDiff={showDiff}
                  />
                </div>
              </div>
            )}

            {pastePrompt && (
              <div className="card stack">
                <h3>Copy prompt / paste JSON</h3>
                <textarea readOnly value={pastePrompt} />
                <button
                  className="btn secondary"
                  onClick={() => navigator.clipboard.writeText(pastePrompt)}
                >
                  Copy prompt
                </button>
                <p className="muted">
                  If ChatGPT turns the prompt into Pasted text.txt, send this with the attachment:
                  Follow the instructions in the attached text. Return only the JSON object.
                </p>
                <button
                  className="btn secondary"
                  onClick={() =>
                    navigator.clipboard.writeText(
                      "Follow the instructions in the attached text. Return only the JSON object."
                    )
                  }
                >
                  Copy ChatGPT instruction
                </button>
                <label>
                  Paste ChatGPT's JSON reply here, not the prompt
                  <textarea
                    placeholder='Paste JSON: {"summary":"...","bullets":[...],"skills":[...]}'
                    value={pasteJson}
                    onChange={(e) => setPasteJson(e.target.value)}
                  />
                </label>
                {error && <div className="banner error">{error}</div>}
                <button
                  className="btn"
                  disabled={!selectedId || !!busy}
                  onClick={() =>
                    run("Applying pasted JSON", async () => {
                      const result = await api.pasteTailor(selectedId, pasteJson);
                      setPastePrompt("");
                      setPasteJson("");
                      setDetail(await api.job(selectedId));
                      const trimmed = (result.result.history || []).some(
                        (step) => step.action === "trim_12pct"
                      );
                      setNotice(
                        trimmed
                          ? `Resume preview updated and kept to ${result.result.pages} page. Some lines were shortened to stay on one page. Click Approve Resume to save the file.`
                          : `Resume preview updated and kept to ${result.result.pages} page. Click Approve Resume to save the file.`
                      );
                      resumePreviewRef.current?.scrollIntoView({ behavior: "smooth", block: "start" });
                    })
                  }
                >
                  Apply pasted JSON
                </button>
              </div>
            )}

            {selectedId && (
              <div className="card stack">
                <h3>Revision loop</h3>
                <textarea
                  placeholder="Ask for a correction, e.g. keep the 99.99% availability metric and mention EKS first."
                  value={revision}
                  onChange={(e) => setRevision(e.target.value)}
                />
                <button
                  className="btn secondary"
                  disabled={!revision || !!busy}
                  onClick={() =>
                    run("Revising resume", async () => {
                      const result = await api.revise(selectedId, revision);
                      if (result.mode === "paste") setPastePrompt(result.prompt);
                      setRevision("");
                      setDetail(await api.job(selectedId));
                    })
                  }
                >
                  Send revision
                </button>
              </div>
            )}

            {applyState && (
              <div className="card stack">
                <h3>Apply status: {applyState.status}</h3>
                <p>{applyState.message}</p>
                {applyState.status === "paused" && (
                  <button className="btn teal" onClick={() => api.applyResume().then(setApplyState)}>
                    Resume after sign-in
                  </button>
                )}
                {applyState.confirmation && <pre className="jd">{applyState.confirmation}</pre>}
              </div>
            )}
          </section>
        )}

        {view === "tracker" && (
          <section className="card stack">
            <div className="row">
              <a className="btn" href="/api/tracker/export.csv">
                Export CSV
              </a>
            </div>
            <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Company</th>
                  <th>Role</th>
                  <th>Score</th>
                  <th>Status</th>
                  <th>Resume</th>
                  <th>JD snapshot</th>
                </tr>
              </thead>
              <tbody>
                {jobs.map((job) => (
                  <tr key={job.job_id}>
                    <td>{job.company}</td>
                    <td>{job.role}</td>
                    <td>{job.fit_score}</td>
                    <td>{job.status}</td>
                    <td>{job.saved_resume_path || "—"}</td>
                    <td className="muted">{(job.jd_snapshot || "").slice(0, 140)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            </div>
          </section>
        )}

        {view === "settings" && config && profile && (
          <section className="grid-2">
            <div className="card stack">
              <h2>AI provider</h2>
              <select
                value={config.ai_provider}
                onChange={(e) => setConfig({ ...config, ai_provider: e.target.value })}
              >
                {providers.map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.label} {p.ready ? "" : "(not detected)"}
                  </option>
                ))}
              </select>
              <label>
                Output directory
                <input
                  value={config.output_dir}
                  onChange={(e) => setConfig({ ...config, output_dir: e.target.value })}
                />
              </label>
              <label>
                Filename prefix
                <input
                  value={config.resume_filename_prefix}
                  onChange={(e) => setConfig({ ...config, resume_filename_prefix: e.target.value })}
                />
              </label>
              <label>
                Dealbreakers (comma separated)
                <input
                  value={(config.dealbreakers || []).join(", ")}
                  onChange={(e) =>
                    setConfig({
                      ...config,
                      dealbreakers: e.target.value.split(",").map((s) => s.trim()).filter(Boolean),
                    })
                  }
                />
              </label>
              <label>
                Daily apply cap
                <input
                  type="number"
                  value={config.apply_daily_cap}
                  onChange={(e) => setConfig({ ...config, apply_daily_cap: Number(e.target.value) })}
                />
              </label>
              <h2>AI credentials</h2>
              <p className="muted">
                Keys stay in the local .env file on this computer. Leave a box blank to keep the saved key.
              </p>
              <label>
                OpenAI API key {keys.openai ? "(saved)" : ""}
                <input
                  type="password"
                  autoComplete="off"
                  value={secrets.openai_api_key}
                  onChange={(e) => setSecrets({ ...secrets, openai_api_key: e.target.value })}
                />
              </label>
              <label>
                Anthropic API key {keys.anthropic ? "(saved)" : ""}
                <input
                  type="password"
                  autoComplete="off"
                  value={secrets.anthropic_api_key}
                  onChange={(e) => setSecrets({ ...secrets, anthropic_api_key: e.target.value })}
                />
              </label>
              <label>
                xAI API key {keys.xai ? "(saved)" : ""}
                <input
                  type="password"
                  autoComplete="off"
                  value={secrets.xai_api_key}
                  onChange={(e) => setSecrets({ ...secrets, xai_api_key: e.target.value })}
                />
              </label>
              <button
                className="btn"
                onClick={() =>
                  run("Saving settings", async () => {
                    await api.saveConfig(config);
                    const saved = await api.saveSecrets(secrets);
                    setKeys(saved.keys || keys);
                    setSecrets({ openai_api_key: "", anthropic_api_key: "", xai_api_key: "" });
                    const prov = await api.providers();
                    setProviders(prov.providers || []);
                  })
                }
              >
                Save settings
              </button>
            </div>
            <div className="card stack">
              <h2>Application profile</h2>
              {[
                "full_name",
                "email",
                "phone",
                "linkedin_url",
                "location",
                "work_authorization",
                "salary_expectation",
                "relocation_preferences",
                "years_of_experience",
                "notice_period",
              ].map((field) => (
                <label key={field}>
                  {field.replaceAll("_", " ")}
                  <input
                    value={profile[field] || ""}
                    onChange={(e) => setProfile({ ...profile, [field]: e.target.value })}
                  />
                </label>
              ))}
              <label style={{ flexDirection: "row", gap: 8, alignItems: "center" }}>
                <input
                  type="checkbox"
                  checked={!!profile.requires_sponsorship}
                  onChange={(e) => setProfile({ ...profile, requires_sponsorship: e.target.checked })}
                />
                Requires sponsorship
              </label>
              <button className="btn" onClick={() => run("Saving profile", () => api.saveProfile(profile))}>
                Save profile
              </button>
            </div>
          </section>
        )}
      </main>
    </div>
  );
}
