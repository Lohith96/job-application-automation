async function request(path, options = {}) {
  const response = await fetch(path, options);
  const contentType = response.headers.get("content-type") || "";
  const body = contentType.includes("application/json")
    ? await response.json()
    : await response.text();
  if (!response.ok) {
    const detail = typeof body === "object" ? body.detail || JSON.stringify(body) : body;
    throw new Error(detail || `Request failed (${response.status})`);
  }
  return body;
}

export const api = {
  health: () => request("/api/health"),
  providers: () => request("/api/providers"),
  config: () => request("/api/config"),
  saveConfig: (data) =>
    request("/api/config", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ data }),
    }),
  saveSecrets: (data) =>
    request("/api/secrets", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(data),
    }),
  profile: () => request("/api/profile"),
  saveProfile: (data) =>
    request("/api/profile", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ data }),
    }),
  resume: () => request("/api/resume/current"),
  uploadResume: (file) => {
    const form = new FormData();
    form.append("file", file);
    return request("/api/resume/upload", { method: "POST", body: form });
  },
  fetchJobs: (payload) =>
    request("/api/jobs/fetch", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }),
  linkedinStatus: () => request("/api/linkedin/status"),
  linkedinLogin: () => request("/api/linkedin/login", { method: "POST" }),
  linkedinResume: () => request("/api/linkedin/resume", { method: "POST" }),
  saveComments: (id, comments) => request(`/api/jobs/${encodeURIComponent(id)}/comments`, {
    method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ comments }),
  }),
  trackJob: (data) => request("/api/jobs/track", {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(data),
  }),
  lessons: () => request("/api/apply/lessons"),
  forgetLesson: (id) => request(id ? `/api/apply/lessons/${id}` : "/api/apply/lessons", { method: "DELETE" }),
  botHealth: () => request("/api/apply/health"),
  jobs: (includeFiltered = true) =>
    request(`/api/jobs?include_filtered=${includeFiltered ? "true" : "false"}`),
  job: (id) => request(`/api/jobs/${id}`),
  refreshJobDescription: (id) => request(`/api/jobs/${id}/description`, { method: "POST" }),
  skip: (id) => request(`/api/jobs/${id}/skip`, { method: "POST" }),
  approveJd: (id) => request(`/api/jobs/${id}/approve-jd?manual=true`, { method: "POST" }),
  pasteTailor: (id, json_text) =>
    request(`/api/jobs/${id}/paste-tailor`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ json_text }),
    }),
  revise: (id, instruction) =>
    request(`/api/jobs/${id}/revise`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ instruction }),
    }),
  suggestions: (id) => request(`/api/jobs/${id}/suggestions`, { method: "POST" }),
  pasteSuggestions: (id, json_text) =>
    request(`/api/jobs/${id}/paste-suggestions`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ json_text }),
    }),
  applySuggestions: (id, payload) =>
    request(`/api/jobs/${id}/apply-suggestions`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }),
  resumePoints: (id, payload) =>
    request(`/api/jobs/${id}/resume-points`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }),
  approveResume: (id) => request(`/api/jobs/${id}/approve-resume`, { method: "POST" }),
  apply: (id, payload = {}) =>
    request(`/api/jobs/${id}/apply`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }),
  applyChat: (body) => request("/api/apply/chat", {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  }),
  applyStatus: () => request("/api/apply/status"),
  applyLiveScreenshot: (stamp) => `/api/apply/live-screenshot?v=${stamp || 0}`,
  applyResume: () => request("/api/apply/resume", { method: "POST" }),
  applyAnswers: () => request("/api/apply/answers"),
  submitApplyAnswers: (answers, skipped, question_id, remember) =>
    request("/api/apply/answers", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ answers, skipped, question_id, remember }),
    }),
  approveApplyReview: (fields) =>
    request("/api/apply/approve", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ fields }),
    }),
  applyStop: () => request("/api/apply/stop", { method: "POST" }),
  tracker: () => request("/api/tracker"),
};
