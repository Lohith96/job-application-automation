import { useEffect, useMemo, useRef, useState } from "react";
import { api } from "./api.js";

const VIEWS = [
  ["fetch", "Fetch jobs"],
  ["review", "Review & tailor"],
  ["tracker", "Tracker"],
  ["settings", "Settings"],
];

const INITIAL_NAV = { view: "fetch", selectedId: null };

const APPLY_STEPS = ["Open", "Fill", "Review", "Submit"];

function applyStage(status) {
  if (status === "opening" || status === "checking") return 0;
  if (status === "uploading" || status === "filling" || status === "questions" || status === "paused") return 1;
  if (status === "review") return 2;
  if (status === "submitting" || status === "applied") return 3;
  return -1;
}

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

function slotTitle(slotId) {
  const id = String(slotId || "");
  if (id === "summary") return "Summary";
  if (id.startsWith("skill_")) return `Skill ${id.slice(6)}`;
  if (id.startsWith("bullet_")) return `Bullet ${id.slice(7)}`;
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

function snippet(text, limit = 92) {
  const value = String(text || "").replace(/\s+/g, " ").trim();
  if (value.length <= limit) return value;
  return `${value.slice(0, limit - 1)}…`;
}

function lastResumeBullet(paragraphs) {
  const bullets = (paragraphs || []).filter(
    (line) => line.slot_id && String(line.slot_id).startsWith("bullet_")
  );
  return bullets[bullets.length - 1] || null;
}

function currentPlacement(item, detail) {
  const needle = String(item?.text || "").trim();
  if (!needle) return null;
  const paragraphs = detail?.tailored_resume?.paragraphs || [];
  const match = paragraphs.find((line) => String(line.text || "").trim() === needle);
  if (match?.slot_id) return match;
  if (item.kind === "change" && item.slot_id) {
    const current = currentSlotText(detail?.job?.tailored_slots, item.slot_id);
    if (String(current || "").trim() === needle) {
      return { slot_id: item.slot_id, text: current };
    }
  }
  return null;
}

function plannedDestination(item, detail) {
  const paragraphs = detail?.tailored_resume?.paragraphs || [];
  const already = currentPlacement(item, detail);
  if (already?.slot_id) {
    return {
      slot_id: already.slot_id,
      mode: "placed",
      label: `On the resume at ${slotTitle(already.slot_id)}.`,
    };
  }
  if (item.kind === "change" && item.slot_id) {
    const current = currentSlotText(detail?.job?.tailored_slots, item.slot_id);
    return {
      slot_id: item.slot_id,
      mode: "replace",
      label: `Goes to ${slotTitle(item.slot_id)} and replaces: ${snippet(current) || "the current line"}`,
    };
  }
  const last = lastResumeBullet(paragraphs);
  return {
    slot_id: last?.slot_id || "",
    mode: "add",
    label: last
      ? `Goes onto the resume as a new bullet after: ${snippet(last.text)}`
      : "Goes onto the resume as a new bullet",
  };
}

function dropDestination(payload, targetId, detail) {
  if (!payload?.text) return "";
  if (payload.source === "resume") {
    return targetId === "off" ? "This bullet will leave the resume." : "";
  }
  if (payload.kind === "change" && payload.slot_id) {
    const current = currentSlotText(detail?.job?.tailored_slots, payload.slot_id);
    return `This rewrite goes to ${slotTitle(payload.slot_id)}: ${snippet(current) || "the current line"}`;
  }
  if (targetId && String(targetId).startsWith("bullet_")) {
    const line = (detail?.tailored_resume?.paragraphs || []).find((item) => item.slot_id === targetId);
    return `This point will replace ${slotTitle(targetId)}: ${snippet(line?.text)}`;
  }
  const last = lastResumeBullet(detail?.tailored_resume?.paragraphs || []);
  return last
    ? `This point will be added after the last resume bullet: ${snippet(last.text)}`
    : "This point will be added to the resume.";
}

function lineEditId(line) {
  if (line?.slot_id) return line.slot_id;
  if (line?.index == null) return "";
  return `para_${line.index}`;
}

function lineCanEdit(line) {
  return Boolean(String(line?.text || "").trim()) && line?.kind !== "heading";
}

function ResumePreview({
  preview,
  diff,
  showDiff,
  editable,
  onDropPoint,
  onDragBullet,
  onEditLine,
  dropOver,
  setDropOver,
  landedSlotId,
}) {
  const changes = useMemo(() => {
    const map = {};
    for (const slot of diff?.slots || []) map[slot.id] = slot;
    return map;
  }, [diff]);
  const [editingId, setEditingId] = useState("");
  const [draft, setDraft] = useState("");

  function closeEditor() {
    setEditingId("");
    setDraft("");
  }

  function saveEditor(line) {
    const next = String(draft || "").trim();
    const current = String(line.text || "").trim();
    closeEditor();
    if (!next || next === current) return;
    onEditLine?.(line, next);
  }

  if (!preview?.paragraphs) return <p className="muted">No resume preview yet.</p>;
  return (
    <div
      className={`drop-target${dropOver === "resume" ? " over" : ""}`}
      onDragOver={(event) => {
        if (!editable) return;
        event.preventDefault();
        setDropOver?.("resume");
      }}
      onDragLeave={() => setDropOver?.("")}
      onDrop={(event) => {
        if (!editable) return;
        event.preventDefault();
        event.stopPropagation();
        setDropOver?.("");
        onDropPoint?.(event, "");
      }}
    >
      {preview.paragraphs.map((line) => {
        const change = line.slot_id ? changes[line.slot_id] : null;
        const isBullet = Boolean(line.slot_id && String(line.slot_id).startsWith("bullet_"));
        const isDropLine = Boolean(line.slot_id);
        const editId = lineEditId(line);
        const canEdit = Boolean(editable && lineCanEdit(line) && editId);
        const isEditing = canEdit && editingId === editId;
        const dropKey = line.slot_id || editId;
        return (
          <div key={`${line.slot_id || "line"}-${line.index}`} className={`resume-edit-row${isEditing ? " editing" : ""}`}>
            {isEditing ? (
              <div
                data-slot-id={line.slot_id || ""}
                className={`resume-line ${line.kind} resume-edit-box${isDropLine ? " resume-drop-line" : ""}${landedSlotId && landedSlotId === line.slot_id ? " landed" : ""}`}
              >
                <textarea
                  value={draft}
                  autoFocus
                  draggable={false}
                  aria-label={`Edit ${line.kind === "bullet" ? "resume bullet" : "resume line"}`}
                  onMouseDown={(event) => event.stopPropagation()}
                  onDragStart={(event) => event.preventDefault()}
                  onChange={(event) => setDraft(event.target.value)}
                  onKeyDown={(event) => {
                    if (event.key === "Escape") {
                      event.preventDefault();
                      closeEditor();
                    }
                    if (event.key === "Enter" && (event.metaKey || event.ctrlKey)) {
                      event.preventDefault();
                      saveEditor(line);
                    }
                  }}
                />
                <div className="row resume-edit-actions">
                  <button
                    type="button"
                    className="btn"
                    onMouseDown={(event) => event.preventDefault()}
                    onClick={() => saveEditor(line)}
                  >
                    Save line
                  </button>
                  <button
                    type="button"
                    className="btn secondary"
                    onMouseDown={(event) => event.preventDefault()}
                    onClick={() => closeEditor()}
                  >
                    Cancel
                  </button>
                </div>
              </div>
            ) : (
              <p
                data-slot-id={line.slot_id || ""}
                className={`resume-line ${line.kind}${showDiff && change ? " changed" : ""}${isDropLine ? " resume-drop-line" : ""}${dropOver === dropKey ? " over" : ""}${landedSlotId && landedSlotId === line.slot_id ? " landed" : ""}${canEdit ? " resume-editable-line" : ""}`}
                draggable={Boolean(editable && isBullet)}
                onDragStart={(event) => {
                  if (!editable || !isBullet) return;
                  onDragBullet?.(event, line);
                }}
                onDragOver={(event) => {
                  if (!editable || !isDropLine) return;
                  event.preventDefault();
                  event.stopPropagation();
                  setDropOver?.(line.slot_id);
                }}
                onDrop={(event) => {
                  if (!editable || !isDropLine) return;
                  event.preventDefault();
                  event.stopPropagation();
                  setDropOver?.("");
                  onDropPoint?.(event, line.slot_id);
                }}
              >
                <span className="resume-line-text">{line.text}</span>
                {canEdit && (
                  <button
                    type="button"
                    className="btn secondary resume-edit-btn"
                    draggable={false}
                    onMouseDown={(event) => event.stopPropagation()}
                    onDragStart={(event) => event.preventDefault()}
                    onClick={(event) => {
                      event.preventDefault();
                      event.stopPropagation();
                      setEditingId(editId);
                      setDraft(line.text || "");
                    }}
                  >
                    Edit
                  </button>
                )}
              </p>
            )}
            {showDiff && change && (
              <p className="resume-line diff-before">Was: {change.before}</p>
            )}
          </div>
        );
      })}
    </div>
  );
}

function readDragPayload(event) {
  try {
    return JSON.parse(event.dataTransfer.getData("application/json") || "{}");
  } catch {
    return {};
  }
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
  const [trackerStatus, setTrackerStatus] = useState("all");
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
  const [removedPoints, setRemovedPoints] = useState([]);
  const [dropOver, setDropOver] = useState("");
  const [selectedPoints, setSelectedPoints] = useState({});
  const [placedPoints, setPlacedPoints] = useState({});
  const [landedSlotId, setLandedSlotId] = useState("");
  const [placementNote, setPlacementNote] = useState("");
  const [dragPayload, setDragPayload] = useState(null);
  const [editBaseline, setEditBaseline] = useState({});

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
    for (const item of [...(suggestions.extra_points || []), ...(suggestions.optional_points || [])]) {
      nextExtras[item.id] = {
        action: "skip",
        text: item.text || "",
        replace_id: item.suggested_replace_id || "",
      };
    }
    setChangeChoices(nextChanges);
    setExtraChoices(nextExtras);
    setSelectedPoints({});
    setPlacedPoints({});
    setLandedSlotId("");
    setPlacementNote("");
  }, [detail?.job?.job_id, suggestionStamp]);

  useEffect(() => {
    if (view !== "tracker") return;
    api.jobs(true).then((jobList) => setJobs(jobList.jobs || [])).catch(() => {});
  }, [view]);

  useEffect(() => {
    setRemovedPoints([]);
    setDragPayload(null);
  }, [detail?.job?.job_id]);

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
          if (state.live_stamp) setApplyLiveStamp(state.live_stamp);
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

  function renderSuggestionCard(item) {
    const placed = placedPoints[item.id];
    const selected = Boolean(selectedPoints[item.id] || placed || pointOnResume(item.text));
    const destination = plannedDestination(item, detail);
    const landedLabel = placed
      ? `On the resume at ${slotTitle(placed.slot_id)}.`
      : destination.label;
    return (
      <div
        className={`drag-card${selected ? " selected" : ""}`}
        key={item.id}
        draggable={!busy}
        onDragStart={(event) =>
          startDrag(event, {
            source: "suggestion",
            kind: item.kind,
            id: item.id,
            slot_id: item.slot_id,
            text: item.text,
          })
        }
        onDragEnd={() => setDragPayload(null)}
      >
        <label className="choice">
          <input
            type="checkbox"
            checked={selected}
            onMouseDown={(event) => event.stopPropagation()}
            onChange={async (event) => {
              const checked = event.target.checked;
              setSelectedPoints((prev) => ({ ...prev, [item.id]: checked }));
              if (checked && !placed && !pointOnResume(item.text)) {
                setPlacementNote(destination.label);
                await placeSuggestion(item);
              }
              if (!checked && (placed || pointOnResume(item.text))) {
                const matchId = placed?.slot_id
                  || resumeBullets.find((line) => String(line.text || "").trim() === item.text.trim())?.slot_id;
                if (matchId && String(matchId).startsWith("bullet_")) {
                  await applyResumePoint({ action: "remove", text: item.text, target_id: matchId });
                  setPlacedPoints((prev) => {
                    const next = { ...prev };
                    delete next[item.id];
                    return next;
                  });
                }
              }
            }}
          />
          Select this point
        </label>
        <div className="muted">{item.kind === "change" ? `${slotLabel(item.slot_id)} · ` : ""}{item.reason}</div>
        {item.kind === "change" && (
          <p className="current-line">Current: {currentSlotText(detail.job?.tailored_slots, item.slot_id)}</p>
        )}
        <p className="point-destination">{landedLabel}</p>
        <label>
          Edit this point before using it
          <textarea
            value={item.text}
            draggable={false}
            onMouseDown={(event) => event.stopPropagation()}
            onDragStart={(event) => event.preventDefault()}
            onFocus={() => setEditBaseline((prev) => ({ ...prev, [item.id]: item.text }))}
            onChange={(event) => updatePointText(item, event.target.value)}
            onBlur={() => commitEditedPoint(item)}
          />
        </label>
      </div>
    );
  }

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
  const previewPages = detail?.pages || detail?.tailored_resume?.pages || 0;
  const previewOverPage = Boolean(detail?.over_page || detail?.tailored_resume?.over_page || previewPages > 1);
  const resumeBullets = (detail?.tailored_resume?.paragraphs || []).filter(
    (line) => line.slot_id && String(line.slot_id).startsWith("bullet_")
  );
  const suggestedPoints = [
    ...(detail?.job?.suggestions_json?.changes || []).map((item) => ({
      id: `change-${item.id}`,
      kind: "change",
      slot_id: item.id,
      text: changeChoices[item.id]?.text ?? item.suggested ?? "",
      reason: item.reason || "",
    })),
    ...(detail?.job?.suggestions_json?.extra_points || []).map((item) => ({
      id: item.id,
      kind: "extra",
      slot_id: "",
      text: extraChoices[item.id]?.text ?? item.text ?? "",
      reason: item.reason || "",
    })),
  ];
  const optionalPoints = (detail?.job?.suggestions_json?.optional_points || []).map((item) => ({
    id: item.id,
    kind: "optional",
    slot_id: "",
    text: extraChoices[item.id]?.text ?? item.text ?? "",
    reason: item.reason || "",
  }));

  function pointOnResume(text) {
    const needle = String(text || "").trim();
    if (!needle) return false;
    return resumeBullets.some((line) => String(line.text || "").trim() === needle)
      || String(detail?.job?.tailored_slots?.summary || "").trim() === needle
      || (detail?.job?.tailored_slots?.skills || []).some((item) => String(item.text || "").trim() === needle);
  }

  function findLandedSlot(nextDetail, text, preferredId = "") {
    const needle = String(text || "").trim();
    const paragraphs = nextDetail?.tailored_resume?.paragraphs || [];
    if (preferredId) {
      const preferred = paragraphs.find((line) => line.slot_id === preferredId);
      if (preferred && String(preferred.text || "").trim() === needle) return preferred;
    }
    return paragraphs.find((line) => String(line.text || "").trim() === needle) || null;
  }

  function keepSuggestionsInPlace(anchorTop) {
    const node = suggestionsRef.current;
    if (!node || anchorTop == null) return;
    const nextTop = node.getBoundingClientRect().top;
    if (Math.abs(nextTop - anchorTop) > 1) {
      window.scrollBy(0, nextTop - anchorTop);
    }
  }

  function revealLandedLine(slotId) {
    const pane = resumePreviewRef.current;
    if (!pane || !slotId) return;
    const line = pane.querySelector(`[data-slot-id="${slotId}"]`);
    if (!line) return;
    const paneRect = pane.getBoundingClientRect();
    const lineRect = line.getBoundingClientRect();
    pane.scrollTop += lineRect.top - paneRect.top - 48;
  }

  function updatePointText(item, text) {
    if (item.kind === "change") {
      setChangeChoices((prev) => ({
        ...prev,
        [item.slot_id]: { ...(prev[item.slot_id] || { action: "keep" }), text },
      }));
      return;
    }
    setExtraChoices((prev) => ({
      ...prev,
      [item.id]: { ...(prev[item.id] || { action: "skip", replace_id: "" }), text },
    }));
  }

  async function applyResumePoint(payload, placement = {}) {
    if (!selectedId || busy) return null;
    const previewEdit = Boolean(placement.previewEdit);
    const anchorTop = previewEdit
      ? resumePreviewRef.current?.getBoundingClientRect().top
      : suggestionsRef.current?.getBoundingClientRect().top;
    let outcome = null;
    await run(previewEdit ? "Saving resume line" : "Updating resume preview", async () => {
      const result = await api.resumePoints(selectedId, payload);
      setPdfStamp(Date.now());
      const nextDetail = await api.job(selectedId);
      setDetail(nextDetail);
      const pages = result.result?.pages || nextDetail.pages || 1;
      const landed = payload.action === "remove"
        ? null
        : findLandedSlot(nextDetail, payload.text, payload.target_id);
      if (payload.action === "remove") {
        setLandedSlotId("");
        setPlacementNote("That bullet was removed from the resume. The preview above is updated.");
      } else if (previewEdit) {
        setLandedSlotId(landed?.slot_id || "");
        setPlacementNote("That resume line was saved. The formatted preview is updated.");
      } else if (landed) {
        setLandedSlotId(landed.slot_id);
        setPlacementNote(`This point landed on the resume at ${slotTitle(landed.slot_id)}: ${snippet(landed.text, 120)}`);
        if (placement.pointId) {
          setPlacedPoints((prev) => ({
            ...prev,
            [placement.pointId]: { text: payload.text, slot_id: landed.slot_id },
          }));
        }
        revealLandedLine(landed.slot_id);
      } else {
        setPlacementNote("The resume preview is updated with this point.");
      }
      if (pages > 1) {
        setNotice(
          previewEdit
            ? `Resume line saved. This resume is ${pages} pages. Drag points off until it fits on one page.`
            : `Resume preview updated. This resume is ${pages} pages. Drag points off until it fits on one page.`
        );
      } else if (previewEdit) {
        setNotice("Resume line saved. The formatted page is still one page.");
      } else {
        setNotice("Resume preview updated with the latest points. The formatted page is still one page.");
      }
      outcome = { result, nextDetail, landed };
    });
    if (previewEdit) {
      const pane = resumePreviewRef.current;
      if (pane && anchorTop != null) {
        const nextTop = pane.getBoundingClientRect().top;
        if (Math.abs(nextTop - anchorTop) > 1) {
          window.scrollBy(0, nextTop - anchorTop);
        }
      }
    } else {
      keepSuggestionsInPlace(anchorTop);
      requestAnimationFrame(() => keepSuggestionsInPlace(anchorTop));
    }
    return outcome;
  }

  async function savePreviewLine(line, text) {
    const cleaned = String(text || "").trim();
    if (!cleaned) {
      setError("Keep some text on that resume line.");
      return;
    }
    if (cleaned === String(line.text || "").trim()) return;
    const targetId = line.slot_id || (line.index == null ? "" : `para_${line.index}`);
    if (!targetId) {
      setError("Choose a resume line to edit.");
      return;
    }
    await applyResumePoint(
      { action: "edit_line", text: cleaned, target_id: targetId },
      { previewEdit: true }
    );
  }

  function startDrag(event, payload) {
    event.dataTransfer.setData("application/json", JSON.stringify(payload));
    event.dataTransfer.effectAllowed = "move";
    setDragPayload(payload);
    setPlacementNote(dropDestination(payload, "", detail) || "Drag this point onto the resume preview.");
  }

  async function placeSuggestion(item, targetId = "") {
    const text = String(item.text || "").trim();
    if (!text) {
      setError("Edit the point so it has text before using it.");
      return;
    }
    if (item.kind === "change" && item.slot_id) {
      await applyResumePoint(
        { action: "apply_line", text, target_id: item.slot_id },
        { pointId: item.id }
      );
      return;
    }
    if (targetId && String(targetId).startsWith("bullet_")) {
      await applyResumePoint(
        { action: "replace", text, target_id: targetId },
        { pointId: item.id }
      );
      return;
    }
    await applyResumePoint(
      { action: "add", text, target_id: targetId || "" },
      { pointId: item.id }
    );
  }

  async function handleResumeDrop(event, targetId) {
    const payload = readDragPayload(event);
    setDragPayload(null);
    if (!payload?.text) return;
    if (payload.source === "resume") return;
    if (pointOnResume(payload.text) && payload.kind !== "change") return;
    const item = {
      id: payload.id || payload.slot_id || payload.text,
      kind: payload.kind,
      slot_id: payload.slot_id || "",
      text: payload.text,
    };
    await placeSuggestion(item, targetId);
  }

  async function handleRemoveDrop(event) {
    const payload = readDragPayload(event);
    setDragPayload(null);
    if (payload?.source !== "resume" || !payload.slot_id) return;
    await applyResumePoint({ action: "remove", text: payload.text || "", target_id: payload.slot_id });
    setRemovedPoints((prev) => {
      if (prev.some((item) => item.text === payload.text)) return prev;
      return [...prev, { id: payload.slot_id, text: payload.text }];
    });
    setPlacedPoints((prev) => {
      const next = { ...prev };
      for (const [id, placed] of Object.entries(next)) {
        if (placed.slot_id === payload.slot_id) delete next[id];
      }
      return next;
    });
  }

  async function commitEditedPoint(item) {
    const placed = placedPoints[item.id];
    const baseline = String(editBaseline[item.id] ?? placed?.text ?? "").trim();
    const alreadyOnResume = Boolean(placed) || pointOnResume(baseline) || pointOnResume(item.text);
    if (!alreadyOnResume) return;
    const text = String(item.text || "").trim();
    if (!text || text === baseline) return;
    if (item.kind === "change" && item.slot_id) {
      await applyResumePoint(
        { action: "apply_line", text, target_id: item.slot_id },
        { pointId: item.id }
      );
      return;
    }
    const targetId = placed?.slot_id
      || resumeBullets.find((line) => String(line.text || "").trim() === baseline)?.slot_id
      || resumeBullets.find((line) => String(line.text || "").trim() === String(placed?.text || "").trim())?.slot_id;
    if (targetId) {
      await applyResumePoint(
        { action: "replace", text, target_id: targetId },
        { pointId: item.id }
      );
    }
  }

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
                {view === "review" && "Approve a JD to tailor the resume, edit a preview line or a suggested point, then select or drag points onto the resume. Drag points off if the preview goes over one page."}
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
                      setNotice(`Tailored resume is ${result.result.pages} page. Review the formatted PDF, drag the points you want onto the resume, then click Approve Resume and save PDF.`);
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
              <p className="muted">Apply with AI uses the signed-in LinkedIn window from fetch.</p>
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
                <div
                  className={`pane${dropOver === "resume" ? " over" : ""}`}
                  ref={resumePreviewRef}
                  onDragOver={(event) => {
                    if (!(detailReady && detail?.tailored_resume && !busy)) return;
                    event.preventDefault();
                    setDropOver("resume");
                    if (dragPayload) setPlacementNote(dropDestination(dragPayload, "resume", detail));
                  }}
                  onDrop={(event) => {
                    if (!(detailReady && detail?.tailored_resume && !busy)) return;
                    event.preventDefault();
                    event.stopPropagation();
                    setDropOver("");
                    handleResumeDrop(event, "");
                  }}
                >
                  <h2>Resume preview</h2>
                  {detailReady && previewOverPage && (
                    <div className="banner page-warning">
                      This preview is {previewPages} pages. Drag points off the resume until it fits on one page.
                    </div>
                  )}
                  {detailReady && detail?.tailored_resume && !previewOverPage && previewPages === 1 && (
                    <div className="banner ok">This preview fits on one page.</div>
                  )}
                  <div className="banner placement-banner">
                    {placementNote || "Select or drag a point to place it. Each suggestion card says where that point goes."}
                  </div>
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
                  <p className="muted">Click Edit on a resume line, including Professional Experience bullets, to change that text. Saving updates the Word file and this preview. Edit a suggested point if needed, then select it or drag it onto a resume line. The highlighted line is where it landed. Drag a bullet off the resume to remove it. The preview updates after each change.</p>
                  <ResumePreview
                    preview={detailReady ? detail?.tailored_resume || detail?.base_resume : null}
                    diff={detailReady ? detail?.job?.diff_json : null}
                    showDiff={showDiff}
                    editable={Boolean(detailReady && detail?.tailored_resume && !busy)}
                    dropOver={dropOver}
                    landedSlotId={landedSlotId}
                    setDropOver={(target) => {
                      setDropOver(target);
                      if (dragPayload && target) setPlacementNote(dropDestination(dragPayload, target, detail));
                    }}
                    onDropPoint={handleResumeDrop}
                    onEditLine={savePreviewLine}
                    onDragBullet={(event, line) =>
                      startDrag(event, { source: "resume", slot_id: line.slot_id, text: line.text, kind: "bullet" })
                    }
                  />
                  <div
                    className={`off-resume${dropOver === "off" ? " over" : ""}`}
                    onDragOver={(event) => {
                      event.preventDefault();
                      setDropOver("off");
                      if (dragPayload) setPlacementNote(dropDestination(dragPayload, "off", detail) || "Drop a resume bullet here to remove it.");
                    }}
                    onDragLeave={() => setDropOver("")}
                    onDrop={(event) => {
                      event.preventDefault();
                      setDropOver("");
                      handleRemoveDrop(event);
                    }}
                  >
                    <strong>Drag points off the resume</strong>
                    <p className="muted">Drop a resume bullet here to remove it. Removed points stay listed so you can drag them back on.</p>
                    {removedPoints.map((item) => (
                      <div
                        className="drag-card"
                        key={`${item.id}-${item.text}`}
                        draggable={!busy}
                        onDragStart={(event) => startDrag(event, { source: "removed", kind: "extra", text: item.text })}
                      >
                        {item.text}
                      </div>
                    ))}
                  </div>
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
                          ? `Resume preview updated and kept to ${result.result.pages} page. Some lines were shortened to stay on one page. Drag the points you want, then click Approve Resume and save PDF.`
                          : `Resume preview updated and kept to ${result.result.pages} page. Drag the points you want, then click Approve Resume and save PDF.`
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
                <h3>Suggested resume points</h3>
                <p className="muted">
                  These cards are full resume bullets taken from the job description. Edit a point if you want to change the wording, then select it or drag it onto the resume. Each card says where the point goes, and the preview highlights that line. Selecting a point keeps you on this list. JD tools that are not already on your resume stay in a separate group so you can add them only if you have hands-on experience.
                </p>
                <div className="banner placement-banner">
                  {placementNote || "Select or drag a point to place it. Each card says where that point goes, and this page stays on the suggestions."}
                </div>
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
                        setNotice("Suggestions updated. Select the points you want, then drag them onto the resume preview.");
                      }
                      setDetail(await api.job(selectedId));
                    })
                  }
                >
                  Refresh suggestions
                </button>
                {suggestedPoints.length === 0 && optionalPoints.length === 0 && (
                  <p className="muted">No distinct resume points suggested yet. Click Refresh suggestions.</p>
                )}
                {suggestedPoints.map((item) => renderSuggestionCard(item))}
                {optionalPoints.length > 0 && (
                  <div className="optional-points stack">
                    <h4>Additional JD-specific points — include if you have hands-on experience</h4>
                    <p className="muted">
                      These bullets use job-description tools that are not already on your resume. They are not added unless you select or drag one.
                    </p>
                    {optionalPoints.map((item) => renderSuggestionCard(item))}
                  </div>
                )}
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
                          setNotice("Suggestions loaded. Select the points you want, then drag them onto the resume preview.");
                        })
                      }
                    >
                      Apply pasted suggestions
                    </button>
                  </div>
                )}
              </div>
            )}

            {applyState && (
              <div className="card stack" ref={applyReviewRef}>
                <div className="apply-status-head">
                  <h3>Apply status</h3>
                  <span className={"status-pill status-" + applyState.status}>{applyState.status}</span>
                </div>
                <ol className="stepper">
                  {APPLY_STEPS.map((step, index) => {
                    const stage = applyStage(applyState.status);
                    const done = applyState.status === "applied" || (stage >= 0 && index < stage);
                    const current = applyState.status !== "applied" && stage === index;
                    const klass = done ? "done" : current ? "current" : "";
                    return (
                      <li key={step} className={klass}>
                        <span className="dot">{done ? "✓" : index + 1}</span>
                        {step}
                      </li>
                    );
                  })}
                </ol>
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
                    {applyState.wall === "manual" ? "Resume" : "Resume after sign-in"}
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
                    {(applyState.questions || []).map((question) => {
                      const detail = (applyState.question_fields || []).find((field) => field.question === question) || {};
                      const options = (detail.options && detail.options.length) ? detail.options : [];
                      const isDate = detail.kind === "date" || ["date", "datetime-local", "month", "week"].includes(detail.input_type);
                      const dateFormat = detail.format || detail.placeholder || "YYYY-MM-DD";
                      const nativeDate = detail.input_type === "date" || dateFormat === "YYYY-MM-DD";
                      return (
                        <div className="stack" key={question}>
                          <div>{question}</div>
                          {isDate && (
                            <p className="muted">Enter this date as {dateFormat}.</p>
                          )}
                          {options.length ? (
                            <div className="choice-row">
                              {options.map((option) => (
                                <button
                                  key={option}
                                  type="button"
                                  className={`btn ${applyAnswers[question] === option ? "teal" : "secondary"}`}
                                  onClick={() => setApplyAnswers({ ...applyAnswers, [question]: option })}
                                >
                                  {option}
                                </button>
                              ))}
                            </div>
                          ) : isDate ? (
                            <input
                              type={nativeDate ? "date" : "text"}
                              placeholder={dateFormat}
                              value={applyAnswers[question] || ""}
                              onChange={(e) => setApplyAnswers({ ...applyAnswers, [question]: e.target.value })}
                            />
                          ) : (
                            <textarea
                              value={applyAnswers[question] || ""}
                              onChange={(e) => setApplyAnswers({ ...applyAnswers, [question]: e.target.value })}
                              placeholder={detail.placeholder || ""}
                            />
                          )}
                        </div>
                      );
                    })}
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
              <label className="tracker-filter">
                Status
                <select value={trackerStatus} onChange={(e) => setTrackerStatus(e.target.value)}>
                  <option value="all">All</option>
                  <option value="applied">Applied</option>
                  <option value="skipped">Skipped</option>
                  <option value="resume_approved">Resume approved</option>
                  <option value="tailored">Tailored</option>
                  <option value="approved_jd">JD approved</option>
                  <option value="new">New</option>
                </select>
              </label>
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
                  <th>LinkedIn</th>
                  <th>Job link</th>
                  <th>Resume</th>
                  <th>JD snapshot</th>
                </tr>
              </thead>
              <tbody>
                {jobs.filter((job) => trackerStatus === "all" || job.status === trackerStatus).map((job) => (
                  <tr key={job.job_id}>
                    <td>{job.company}</td>
                    <td>{job.role}</td>
                    <td>{job.fit_score}</td>
                    <td>{job.status}</td>
                    <td>
                      {job.linkedin_url ? (
                        <a href={job.linkedin_url} target="_blank" rel="noreferrer">LinkedIn</a>
                      ) : "—"}
                    </td>
                    <td>
                      {job.job_url ? (
                        <a href={job.job_url} target="_blank" rel="noreferrer">Job link</a>
                      ) : "—"}
                    </td>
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
