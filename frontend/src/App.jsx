import { useEffect, useMemo, useRef, useState } from "react";
import { api } from "./api.js";

const VIEWS = [
  ["fetch", "Fetch jobs"],
  ["review", "Review & tailor"],
  ["tracker", "Tracker"],
  ["settings", "Settings"],
];

const INITIAL_NAV = { view: "fetch", selectedId: null };

function normalizeNav(nav) {
  const view = VIEWS.some(([id]) => id === nav?.view) ? nav.view : "fetch";
  const selectedId = nav?.selectedId ? String(nav.selectedId) : null;
  return { view, selectedId };
}

function sameNav(left, right) {
  const a = normalizeNav(left);
  const b = normalizeNav(right);
  return a.view === b.view && a.selectedId === b.selectedId;
}

function navToHash(nav) {
  const { view, selectedId } = normalizeNav(nav);
  if (selectedId) return `#/${view}/${encodeURIComponent(selectedId)}`;
  return `#/${view}`;
}

function navFromLocation() {
  const raw = String(window.location.hash || "").replace(/^#\/?/, "");
  if (!raw) return { ...INITIAL_NAV };
  const [viewPart, jobPart] = raw.split("/");
  return normalizeNav({
    view: viewPart,
    selectedId: jobPart ? decodeURIComponent(jobPart) : null,
  });
}

function currentSlotText(slots, slotId) {
  if (!slots || !slotId) return "";
  if (slotId === "summary") return slots.summary || "";
  for (const item of [...(slots.bullets || []), ...(slots.skills || [])]) {
    if (item.id === slotId) return item.text || "";
  }
  return "";
}

function slotLabel(slotId) {
  if (slotId === "summary") return "Summary";
  if (String(slotId || "").startsWith("skill_")) return "Skill";
  if (String(slotId || "").startsWith("bullet_")) return "Bullet";
  return "Line";
}

function jdLooksComplete(job) {
  const text = String(job?.jd_snapshot || "").trim();
  if (!text) return false;
  const lines = text.split("\n").map((line) => line.replace(/\s+/g, " ").trim()).filter(Boolean);
  const stubLines = [job?.role, job?.company, job?.location].map((part) => String(part || "").replace(/\s+/g, " ").trim()).filter(Boolean);
  if (stubLines.length && lines.join("\n") === stubLines.join("\n")) return false;
  const collapsed = text.replace(/\s+/g, " ");
  if (collapsed.length >= 220 || lines.length >= 6 || lines.some((line) => line.length >= 90)) return true;
  const role = String(job?.role || "").replace(/\s+/g, " ").trim().toLowerCase();
  const company = String(job?.company || "").replace(/\s+/g, " ").trim().toLowerCase();
  const location = String(job?.location || "").replace(/\s+/g, " ").trim().toLowerCase();
  if (role && lines[0]?.toLowerCase() === role && lines.length <= 4) {
    const body = lines.slice(1);
    if (body.length && body.every((line) => [company, location].includes(line.toLowerCase()) || (line.length <= 40 && line.includes(",")))) {
      return false;
    }
  }
  return true;
}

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
  const startingNav = typeof window === "undefined" ? INITIAL_NAV : navFromLocation();
  const [navHistory, setNavHistory] = useState({ entries: [startingNav], index: 0 });
  const navRef = useRef(navHistory);
  navRef.current = navHistory;
  const view = navHistory.entries[navHistory.index]?.view || "fetch";
  const selectedId = navHistory.entries[navHistory.index]?.selectedId || null;
  const canGoBack = navHistory.index > 0;
  const canGoForward = navHistory.index < navHistory.entries.length - 1;
  const [config, setConfig] = useState(null);
  const [profile, setProfile] = useState(null);
  const [providers, setProviders] = useState([]);
  const [resume, setResume] = useState({ loaded: false });
  const [jobs, setJobs] = useState([]);
  const [detail, setDetail] = useState(null);
  const [showDiff, setShowDiff] = useState(false);
  const [pastePrompt, setPastePrompt] = useState("");
  const [pasteJson, setPasteJson] = useState("");
  const [revision, setRevision] = useState("");
  const [applyState, setApplyState] = useState(null);
  const [applyAnswers, setApplyAnswers] = useState({});
  const [reviewFields, setReviewFields] = useState({});
  const [applyLiveStamp, setApplyLiveStamp] = useState(0);
  const [savedApplyAnswers, setSavedApplyAnswers] = useState({});
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [includeFiltered, setIncludeFiltered] = useState(false);
  const [linkedin, setLinkedin] = useState({ signed_in: false, message: "LinkedIn is not signed in yet." });
  const [detailsPending, setDetailsPending] = useState(false);
  const resumePreviewRef = useRef(null);
  const suggestionsRef = useRef(null);
  const applyReviewRef = useRef(null);
  const [keys, setKeys] = useState({ openai: false, anthropic: false, xai: false });
  const [secrets, setSecrets] = useState({ openai_api_key: "", anthropic_api_key: "", xai_api_key: "" });
  const [pdfStamp, setPdfStamp] = useState(0);
  const [changeChoices, setChangeChoices] = useState({});
  const [extraChoices, setExtraChoices] = useState({});
  const [suggestPrompt, setSuggestPrompt] = useState("");
  const [suggestJson, setSuggestJson] = useState("");

  const selected = (detail?.job?.job_id === selectedId ? detail.job : null) || jobs.find((j) => j.job_id === selectedId) || detail?.job;
  const detailReady = detail?.job?.job_id === selectedId;
  const jdReady = jdLooksComplete(selected);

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

  function navigateTo(nextView, nextSelectedId = selectedId) {
    const next = normalizeNav({ view: nextView, selectedId: nextSelectedId || null });
    const prev = navRef.current;
    const current = prev.entries[prev.index];
    setNotice("");
    setError("");
    if (sameNav(current, next)) return;
    const entries = [...prev.entries.slice(0, prev.index + 1), next];
    const updated = { entries, index: entries.length - 1 };
    navRef.current = updated;
    setNavHistory(updated);
    window.history.pushState({ jssNav: true, index: updated.index }, "", navToHash(next));
  }

  function goBack() {
    if (navRef.current.index <= 0) return;
    window.history.back();
  }

  function goForward() {
    if (navRef.current.index >= navRef.current.entries.length - 1) return;
    window.history.forward();
  }

  useEffect(() => {
    const start = navFromLocation();
    const initial = { entries: [start], index: 0 };
    navRef.current = initial;
    setNavHistory(initial);
    window.history.replaceState({ jssNav: true, index: 0 }, "", navToHash(start));

    function onPopState(event) {
      const parsed = navFromLocation();
      const index = event.state?.jssNav ? event.state.index : null;
      setNavHistory((prev) => {
        let updated;
        if (typeof index === "number" && prev.entries[index]) {
          const entries = prev.entries.slice();
          entries[index] = parsed;
          updated = { entries, index };
        } else {
          updated = { entries: [parsed], index: 0 };
        }
        navRef.current = updated;
        return updated;
      });
      setNotice("");
      setError("");
    }

    window.addEventListener("popstate", onPopState);
    return () => window.removeEventListener("popstate", onPopState);
  }, []);

  useEffect(() => {
    refresh().catch((err) => setError(err.message));
    api.applyAnswers().then((body) => setSavedApplyAnswers(body.answers || {})).catch(() => {});
  }, []);

  useEffect(() => {
    if (!selectedId) return;
    let cancelled = false;
    api.job(selectedId)
      .then((data) => {
        if (cancelled) return;
        setDetail(data);
        if (data?.job) {
          setJobs((prev) => {
            const current = prev.find((job) => job.job_id === data.job.job_id);
            if (
              current &&
              current.jd_snapshot === data.job.jd_snapshot &&
              current.fit_score === data.job.fit_score
            ) {
              return prev;
            }
            return prev.map((job) => (job.job_id === data.job.job_id ? { ...job, ...data.job } : job));
          });
        }
      })
      .catch((err) => {
        if (!cancelled) setError(err.message);
      });
    return () => {
      cancelled = true;
    };
  }, [selectedId, jobs]);

  const suggestionStamp = JSON.stringify(detail?.job?.suggestions_json || {});
  useEffect(() => {
    const suggestions = detail?.job?.suggestions_json || {};
    const nextChanges = {};
    for (const item of suggestions.changes || []) {
      nextChanges[item.id] = { action: "keep", text: item.suggested || "" };
    }
    const nextExtras = {};
    for (const item of suggestions.extra_points || []) {
      nextExtras[item.id] = {
        action: "skip",
        text: item.text || "",
        replace_id: item.suggested_replace_id || "",
      };
    }
    setChangeChoices(nextChanges);
    setExtraChoices(nextExtras);
  }, [detail?.job?.job_id, suggestionStamp]);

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
    if (applyState?.status && !["idle", "stopped"].includes(applyState.status)) {
      const timer = setInterval(() => {
        api.applyStatus().then((state) => {
          setApplyState(state);
          setApplyLiveStamp(state.live_stamp || Date.now());
        }).catch(() => {});
      }, 700);
      return () => clearInterval(timer);
    }
  }, [applyState?.status]);

  useEffect(() => {
    if (applyState?.status === "review" || applyState?.status === "questions") {
      applyReviewRef.current?.scrollIntoView({ behavior: "smooth", block: "start" });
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
              onClick={() => navigateTo(id)}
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
          <div className="topbar-heading">
            <div className="nav-history">
              <button type="button" className="btn secondary" disabled={!canGoBack} onClick={goBack}>
                Back
              </button>
              <button type="button" className="btn secondary" disabled={!canGoForward} onClick={goForward}>
                Forward
              </button>
            </div>
            <div>
              <h1>{VIEWS.find((v) => v[0] === view)?.[1]}</h1>
              <div className="muted">
                {view === "fetch" && "Sign in to LinkedIn, fetch your Page 1 results, then score them against the uploaded resume. Click a job role to open it."}
                {view === "review" && "Approve a JD to tailor the resume, choose which suggested lines and extra points to keep or replace, then save the PDF locally."}
                {view === "tracker" && "Every stored job, JD snapshot, status, and saved resume path."}
                {view === "settings" && "Switch AI providers, output paths, dealbreakers, and application profile fields."}
              </div>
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
                    <button
                      type="button"
                      className="job-role"
                      onClick={() => navigateTo("review", job.job_id)}
                    >
                      {job.role}
                    </button>
                    {" · "}
                    {job.company}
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
                  <div className="score">{job.fit_score}</div>
                </div>
              ))}
            </div>
          </section>
        )}

        {view === "review" && (
          <section className="stack">
            {config?.ai_provider === "paste" && (
              <div className="banner">
                Copy/paste mode is manual. Save an OpenAI, Anthropic, or xAI API key in Settings to tailor automatically after Approve JD. A ChatGPT Plus plan is separate from the API.
              </div>
            )}
            {["openai_api", "anthropic_api", "xai_api"].includes(config?.ai_provider) && (
              <div className="banner">
                Approve JD sends the resume slots and job description to the selected API, then shows the formatted one-page PDF.
              </div>
            )}
            <div className="card row">
              <select
                value={selectedId || ""}
                onChange={(e) => navigateTo("review", e.target.value || null)}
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
                    navigateTo("review", null);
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
                      setPdfStamp(Date.now());
                      if (result.suggestions?.mode === "paste") setSuggestPrompt(result.suggestions.prompt || "");
                      if (result.suggestions?.mode === "error") setError(result.suggestions.detail || "Suggestions could not be generated.");
                      setNotice(`Tailored resume is ${result.result.pages} page. Review the formatted PDF, choose keep or replace, then click Approve Resume and save PDF.`);
                      suggestionsRef.current?.scrollIntoView({ behavior: "smooth", block: "start" });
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
                    setPdfStamp(Date.now());
                    setNotice(
                      result.saved_pdf_path
                        ? `Saved ${result.saved_resume_path} and ${result.saved_pdf_path}`
                        : `Saved ${result.saved_resume_path}`
                    );
                  })
                }
              >
                Approve Resume and save PDF
              </button>
              <button
                className="btn"
                disabled={!selectedId || !!busy}
                onClick={() =>
                  run("Starting apply workflow", async () => {
                    const state = await api.apply(selectedId, { headless: false });
                    setApplyState(state);
                    setReviewFields({});
                    setApplyLiveStamp(state.live_stamp || Date.now());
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
                  {!jdReady && (
                    <div className="banner">
                      The full LinkedIn job description is still downloading. Title, company, and location are shown until that finishes.
                      <div className="row" style={{ marginTop: 8 }}>
                        <button
                          className="btn secondary"
                          disabled={!selectedId || !!busy}
                          onClick={() =>
                            run("Downloading job description", async () => {
                              const result = await api.refreshJobDescription(selectedId);
                              setDetail(await api.job(selectedId));
                              if (result.job) {
                                setJobs((prev) =>
                                  prev.map((job) => (job.job_id === result.job.job_id ? { ...job, ...result.job } : job))
                                );
                              }
                              setNotice(
                                result.jd_complete
                                  ? "Full job description loaded."
                                  : "LinkedIn did not return the full job description yet. Try Download description again."
                              );
                            })
                          }
                        >
                          Download description
                        </button>
                      </div>
                    </div>
                  )}
                  <div className="jd">{selected.jd_snapshot}</div>
                </div>
                <div className="pane" ref={resumePreviewRef}>
                  <h2>Resume preview</h2>
                  {detailReady && detail?.tailored_resume && (
                    <div className="stack">
                      <div className="row">
                        <a
                          className="btn secondary"
                          href={`/api/jobs/${selectedId}/pdf?v=${pdfStamp}`}
                          target="_blank"
                          rel="noreferrer"
                        >
                          Open formatted PDF
                        </a>
                      </div>
                      <img
                        key={`${selectedId}-${pdfStamp}`}
                        className="resume-pdf-image"
                        alt="Formatted resume PDF"
                        src={`/api/jobs/${selectedId}/pdf-preview.png?v=${pdfStamp}`}
                      />
                    </div>
                  )}
                  <ResumePreview
                    preview={detailReady ? detail?.tailored_resume || detail?.base_resume : null}
                    diff={detailReady ? detail?.job?.diff_json : null}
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
                      setPdfStamp(Date.now());
                      if (result.suggestions?.mode === "paste") setSuggestPrompt(result.suggestions.prompt || "");
                      if (result.suggestions?.mode === "error") setError(result.suggestions.detail || "Suggestions could not be generated.");
                      setDetail(await api.job(selectedId));
                      const trimmed = (result.result.history || []).some(
                        (step) => step.action === "trim_12pct"
                      );
                      setNotice(
                        trimmed
                          ? `Resume preview updated and kept to ${result.result.pages} page. Some lines were shortened to stay on one page. Choose keep or replace, then click Approve Resume and save PDF.`
                          : `Resume preview updated and kept to ${result.result.pages} page. Choose keep or replace, then click Approve Resume and save PDF.`
                      );
                      suggestionsRef.current?.scrollIntoView({ behavior: "smooth", block: "start" });
                    })
                  }
                >
                  Apply pasted JSON
                </button>
              </div>
            )}

            {selectedId && detailReady && detail?.tailored_resume && (
              <div className="card stack">
                <h3>Suggest a change</h3>
                <p className="muted">
                  Describe any change you want in the tailored resume. The Word file and PDF preview update after the revision.
                </p>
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
                      else setPdfStamp(Date.now());
                      if (result.suggestions?.mode === "paste") setSuggestPrompt(result.suggestions.prompt || "");
                      if (result.suggestions?.mode === "error") setError(result.suggestions.detail || "Suggestions could not be generated.");
                      setRevision("");
                      setDetail(await api.job(selectedId));
                    })
                  }
                >
                  Apply suggested change
                </button>
              </div>
            )}

            {selectedId && detailReady && detail?.tailored_resume && (
              <div className="card stack" ref={suggestionsRef}>
                <h3>Suggested changes</h3>
                <p className="muted">
                  These suggestions come from the job description: ATS skills, tools, and keywords your resume already supports. Keep the current line, or replace it with the suggested wording. Applied choices update the .docx.
                </p>
                <button
                  className="btn secondary"
                  disabled={!!busy}
                  onClick={() =>
                    run("Loading suggestions", async () => {
                      const result = await api.suggestions(selectedId);
                      if (result.suggestions?.mode === "paste") {
                        setSuggestPrompt(result.suggestions.prompt || "");
                        setNotice("Copy the suggestions prompt into your AI chat, then paste the JSON reply below.");
                      } else {
                        setSuggestPrompt("");
                        setNotice("Suggestions updated. Choose keep or replace, then apply them to the resume.");
                      }
                      setDetail(await api.job(selectedId));
                    })
                  }
                >
                  Refresh suggestions
                </button>
                {(detail.job?.suggestions_json?.changes || []).length === 0 && (
                  <p className="muted">No line changes suggested yet.</p>
                )}
                {(detail.job?.suggestions_json?.changes || []).map((item) => (
                  <div className="suggestion" key={item.id}>
                    <div className="muted">{slotLabel(item.id)} · {item.reason}</div>
                    <p className="current-line">Current: {currentSlotText(detail.job?.tailored_slots, item.id)}</p>
                    <textarea
                      value={changeChoices[item.id]?.text || item.suggested || ""}
                      onChange={(e) =>
                        setChangeChoices({
                          ...changeChoices,
                          [item.id]: { ...(changeChoices[item.id] || {}), text: e.target.value },
                        })
                      }
                    />
                    <div className="row">
                      <label className="choice">
                        <input
                          type="radio"
                          name={`change-${item.id}`}
                          checked={(changeChoices[item.id]?.action || "keep") === "keep"}
                          onChange={() =>
                            setChangeChoices({
                              ...changeChoices,
                              [item.id]: { ...(changeChoices[item.id] || { text: item.suggested }), action: "keep" },
                            })
                          }
                        />
                        Keep current
                      </label>
                      <label className="choice">
                        <input
                          type="radio"
                          name={`change-${item.id}`}
                          checked={changeChoices[item.id]?.action === "replace"}
                          onChange={() =>
                            setChangeChoices({
                              ...changeChoices,
                              [item.id]: { ...(changeChoices[item.id] || { text: item.suggested }), action: "replace" },
                            })
                          }
                        />
                        Replace with suggestion
                      </label>
                    </div>
                  </div>
                ))}
              </div>
            )}

            {selectedId && detailReady && detail?.tailored_resume && (
              <div className="card stack">
                <h3>More resume points</h3>
                <p className="muted">
                  These extra points cover job-description responsibilities using experience already on your resume. Replace a weaker bullet so the resume stays one page. Skip a point to leave the current bullet unchanged.
                </p>
                {(detail.job?.suggestions_json?.extra_points || []).length === 0 && (
                  <p className="muted">No extra points suggested yet.</p>
                )}
                {(detail.job?.suggestions_json?.extra_points || []).map((item) => (
                  <div className="suggestion" key={item.id}>
                    <div className="muted">{item.reason}</div>
                    {item.suggested_replace_id && (
                      <p className="current-line">
                        Suggested replacement: {currentSlotText(detail.job?.tailored_slots, item.suggested_replace_id)}
                      </p>
                    )}
                    <textarea
                      value={extraChoices[item.id]?.text || item.text || ""}
                      onChange={(e) =>
                        setExtraChoices({
                          ...extraChoices,
                          [item.id]: { ...(extraChoices[item.id] || {}), text: e.target.value },
                        })
                      }
                    />
                    <div className="row">
                      <label className="choice">
                        <input
                          type="radio"
                          name={`extra-${item.id}`}
                          checked={(extraChoices[item.id]?.action || "skip") === "skip"}
                          onChange={() =>
                            setExtraChoices({
                              ...extraChoices,
                              [item.id]: {
                                ...(extraChoices[item.id] || { text: item.text, replace_id: item.suggested_replace_id }),
                                action: "skip",
                              },
                            })
                          }
                        />
                        Keep current bullet
                      </label>
                      <label className="choice">
                        <input
                          type="radio"
                          name={`extra-${item.id}`}
                          checked={extraChoices[item.id]?.action === "replace"}
                          onChange={() =>
                            setExtraChoices({
                              ...extraChoices,
                              [item.id]: {
                                ...(extraChoices[item.id] || { text: item.text, replace_id: item.suggested_replace_id }),
                                action: "replace",
                              },
                            })
                          }
                        />
                        Replace a bullet
                      </label>
                      <select
                        value={extraChoices[item.id]?.replace_id || item.suggested_replace_id || ""}
                        onChange={(e) =>
                          setExtraChoices({
                            ...extraChoices,
                            [item.id]: { ...(extraChoices[item.id] || { text: item.text, action: "skip" }), replace_id: e.target.value },
                          })
                        }
                      >
                        <option value="">Choose bullet to replace</option>
                        {(detail.tailored_resume?.paragraphs || [])
                          .filter((line) => line.slot_id && String(line.slot_id).startsWith("bullet_"))
                          .map((line) => (
                            <option key={line.slot_id} value={line.slot_id}>
                              {line.text.slice(0, 90)}
                            </option>
                          ))}
                      </select>
                    </div>
                  </div>
                ))}
                {suggestPrompt && (
                  <div className="stack">
                    <textarea readOnly value={suggestPrompt} />
                    <button className="btn secondary" onClick={() => navigator.clipboard.writeText(suggestPrompt)}>
                      Copy suggestions prompt
                    </button>
                    <textarea
                      placeholder='Paste JSON: {"changes":[...],"extra_points":[...]}'
                      value={suggestJson}
                      onChange={(e) => setSuggestJson(e.target.value)}
                    />
                    <button
                      className="btn"
                      disabled={!suggestJson || !!busy}
                      onClick={() =>
                        run("Applying pasted suggestions", async () => {
                          await api.pasteSuggestions(selectedId, suggestJson);
                          setSuggestJson("");
                          setSuggestPrompt("");
                          setDetail(await api.job(selectedId));
                          setNotice("Suggestions loaded. Choose keep or replace, then apply them to the resume.");
                        })
                      }
                    >
                      Apply pasted suggestions
                    </button>
                  </div>
                )}
                <button
                  className="btn teal"
                  disabled={!!busy}
                  onClick={() =>
                    run("Applying keep and replace choices", async () => {
                      const extras = Object.entries(extraChoices).map(([id, choice]) => ({
                        id,
                        action: choice.action || "skip",
                        text: choice.text || "",
                        replace_id: choice.replace_id || "",
                      }));
                      const missingTarget = extras.find((item) => item.action === "replace" && !item.replace_id);
                      if (missingTarget) {
                        throw new Error("Choose which bullet each extra point should replace.");
                      }
                      const result = await api.applySuggestions(selectedId, {
                        changes: Object.entries(changeChoices).map(([id, choice]) => ({
                          id,
                          action: choice.action || "keep",
                          text: choice.text || "",
                        })),
                        extras,
                      });
                      setPdfStamp(Date.now());
                      setDetail(await api.job(selectedId));
                      const replacedChanges = Object.values(changeChoices).filter((choice) => choice.action === "replace").length;
                      const replacedExtras = Object.values(extraChoices).filter((choice) => choice.action === "replace").length;
                      setNotice(
                        `Resume updated in the Word file and kept to ${result.result.pages} page. Replaced ${replacedChanges} suggested line${replacedChanges === 1 ? "" : "s"} and ${replacedExtras} extra point${replacedExtras === 1 ? "" : "s"}. Review the PDF, then click Approve Resume and save PDF.`
                      );
                      resumePreviewRef.current?.scrollIntoView({ behavior: "smooth", block: "start" });
                    })
                  }
                >
                  Apply keep and replace choices
                </button>
              </div>
            )}

            {applyState && (
              <div className="card stack" ref={applyReviewRef}>
                <h3>Apply status: {applyState.status}</h3>
                <p>{applyState.message}</p>
                {applyState.live_stamp ? (
                  <div className="stack">
                    <p className="muted">Live view of the application browser</p>
                    <img
                      className="apply-live-shot"
                      alt="Live application browser"
                      src={api.applyLiveScreenshot(applyLiveStamp || applyState.live_stamp)}
                    />
                  </div>
                ) : null}
                {applyState.status === "applied" && (
                  <button className="btn secondary" onClick={() => api.applyStop().then(setApplyState).catch((err) => setError(err.message))}>
                    Close apply browser
                  </button>
                )}
                {applyState.status === "paused" && (
                  <button className="btn teal" onClick={() => api.applyResume().then(setApplyState)}>
                    Resume after sign-in
                  </button>
                )}
                {applyState.status === "review" && (
                  <div className="stack">
                    <p>Review every field before this application is submitted. You can edit a value, then approve it.</p>
                    <p>
                      <strong>{applyState.review?.company}</strong> · {applyState.review?.role}
                    </p>
                    <p className="muted">Resume: {applyState.review?.resume}</p>
                    {(applyState.review?.fields || []).map((field) => {
                      const value = reviewFields[field.label] ?? field.value ?? "";
                      const long = value.length > 90 || String(field.label || "").includes("?");
                      return (
                        <label key={field.label}>
                          {field.label}
                          {long ? (
                            <textarea
                              value={value}
                              onChange={(e) => setReviewFields({ ...reviewFields, [field.label]: e.target.value })}
                            />
                          ) : (
                            <input
                              value={value}
                              onChange={(e) => setReviewFields({ ...reviewFields, [field.label]: e.target.value })}
                            />
                          )}
                        </label>
                      );
                    })}
                    {applyState.review?.screenshot && (
                      <img
                        className="apply-review-shot"
                        alt="Filled application review"
                        src={`/api/apply/review-screenshot?v=${applyState.job_id}`}
                      />
                    )}
                    <button
                      className="btn teal"
                      onClick={() => {
                        const fields = {};
                        for (const field of applyState.review?.fields || []) {
                          fields[field.label] = reviewFields[field.label] ?? field.value ?? "";
                        }
                        api.approveApplyReview(fields).then((state) => {
                          setApplyState(state);
                          setReviewFields({});
                        }).catch((err) => setError(err.message));
                      }}
                    >
                      Approve and submit
                    </button>
                    <button
                      className="btn secondary"
                      onClick={() => api.applyStop().then(setApplyState).catch((err) => setError(err.message))}
                    >
                      Cancel application
                    </button>
                  </div>
                )}
                {applyState.status === "questions" && (
                  <div className="stack">
                    <p>The application asked something that is not in your profile or saved answers. Your reply is remembered for later applications.</p>
                    {(applyState.questions || []).map((question) => (
                      <label key={question}>
                        {question}
                        <textarea
                          value={applyAnswers[question] || ""}
                          onChange={(e) => setApplyAnswers({ ...applyAnswers, [question]: e.target.value })}
                        />
                      </label>
                    ))}
                    <button
                      className="btn teal"
                      disabled={(applyState.questions || []).some((question) => !(applyAnswers[question] || "").trim())}
                      onClick={() =>
                        api.submitApplyAnswers(applyAnswers).then((state) => {
                          setApplyState(state);
                          setApplyAnswers({});
                          api.applyAnswers().then((body) => setSavedApplyAnswers(body.answers || {})).catch(() => {});
                        })
                      }
                    >
                      Save answers and continue
                    </button>
                  </div>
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
                    <td>
                      {job.saved_resume_path || "—"}
                      {job.saved_pdf_path ? (
                        <>
                          <br />
                          <a href={`/api/jobs/${job.job_id}/pdf`} target="_blank" rel="noreferrer">
                            Open PDF
                          </a>
                        </>
                      ) : null}
                    </td>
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
              <p className="muted">
                For full automation, save an API key and use OpenAI, Anthropic, or xAI. ChatGPT Plus does not include API access.
              </p>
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
                Enter the model name and API key here, then click Save settings. Keys stay in the local .env file on this computer. Leave a key box blank to keep the saved key.
              </p>
              <p className="muted">
                Recommended cheap model: OpenAI gpt-6-luna. Anthropic claude-haiku-5-5 is the same price. For xAI, grok-4.3 is the cheaper listed model.
              </p>
              <label>
                OpenAI model
                <input
                  value={config.openai_model || "gpt-6-luna"}
                  onChange={(e) => setConfig({ ...config, openai_model: e.target.value })}
                />
              </label>
              <label>
                Anthropic model
                <input
                  value={config.anthropic_model || "claude-haiku-5-5"}
                  onChange={(e) => setConfig({ ...config, anthropic_model: e.target.value })}
                />
              </label>
              <label>
                xAI model
                <input
                  value={config.xai_model || "grok-4.3"}
                  onChange={(e) => setConfig({ ...config, xai_model: e.target.value })}
                />
              </label>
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
                    const [cfg, prov] = await Promise.all([api.config(), api.providers()]);
                    setConfig(cfg);
                    setProviders(prov.providers || []);
                    if (saved.switched) {
                      setNotice("API key saved. Approve JD will now tailor the resume automatically.");
                    }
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
              <h2>Remembered application answers</h2>
              {Object.keys(savedApplyAnswers).length === 0 && (
                <p className="muted">Answers you give during Apply with AI are saved here and reused later.</p>
              )}
              {Object.entries(savedApplyAnswers).map(([question, answer]) => (
                <p key={question}>
                  <strong>{question}</strong>
                  <br />
                  {answer}
                </p>
              ))}
            </div>
          </section>
        )}
      </main>
    </div>
  );
}
