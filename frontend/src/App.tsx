import React, { useCallback, useEffect, useMemo, useState } from "react";
import { NavLink, Route, Routes, useLocation, useNavigate, useParams } from "react-router-dom";
import {
  Activity, ArrowDownRight, ArrowRight, ArrowUpRight, Boxes, Check, CheckCircle2,
  ChevronDown, ChevronLeft, ChevronRight, CircleAlert, Clock3, Code2, Copy,
  Cpu, ExternalLink, FileJson, Filter, Gauge, LayoutDashboard, ListFilter,
  LoaderCircle, Menu, Plus, RefreshCw, Search, Server, Settings2, ShieldCheck,
  Terminal, Timer, X, Zap
} from "lucide-react";
import {
  Area, AreaChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis
} from "recharts";
import { api } from "./api";
import type { Job, JobStats, JobStatus, Paginated } from "./types";

const statusOrder: JobStatus[] = ["queued", "running", "succeeded", "failed", "dead"];
const statusLabel: Record<JobStatus, string> = {
  queued: "Queued", running: "Running", succeeded: "Succeeded", failed: "Retrying", dead: "Dead"
};
const priorityLabel = (value: number) => value === 10 ? "High" : value === 0 ? "Low" : "Normal";
const shortId = (id: string) => id.length > 13 ? `${id.slice(0, 8)}…${id.slice(-4)}` : id;
const dateTime = (value?: string | null) => value ? new Date(value).toLocaleString([], { dateStyle: "medium", timeStyle: "short" }) : "—";
const relative = (value?: string | null) => {
  if (!value) return "Not started";
  const diff = Date.now() - new Date(value).getTime();
  if (diff < 60_000) return "Just now";
  if (diff < 3_600_000) return `${Math.floor(diff / 60_000)}m ago`;
  if (diff < 86_400_000) return `${Math.floor(diff / 3_600_000)}h ago`;
  return `${Math.floor(diff / 86_400_000)}d ago`;
};

function StatusBadge({ status }: { status: JobStatus }) {
  return <span className={`status status-${status}`}><i />{statusLabel[status]}</span>;
}
function PriorityBadge({ priority }: { priority: number }) {
  return <span className={`priority priority-${priorityLabel(priority).toLowerCase()}`}>{priorityLabel(priority)}</span>;
}
function PageTitle({ eyebrow, title, subtitle, action }: { eyebrow: string; title: string; subtitle: string; action?: React.ReactNode }) {
  return <div className="page-title"><div><div className="eyebrow">{eyebrow}</div><h1>{title}</h1><p>{subtitle}</p></div>{action}</div>;
}
function Empty({ title, detail }: { title: string; detail: string }) {
  return <div className="empty"><div className="empty-icon"><Boxes size={22}/></div><strong>{title}</strong><span>{detail}</span></div>;
}
function ErrorBanner({ message, retry }: { message: string; retry?: () => void }) {
  return <div className="error-banner"><CircleAlert size={17}/><span>{message}</span>{retry && <button className="text-button" onClick={retry}>Retry</button>}</div>;
}

function Shell({ children }: { children: React.ReactNode }) {
  const [mobileOpen, setMobileOpen] = useState(false);
  const [health, setHealth] = useState<"checking" | "online" | "offline">("checking");
  const location = useLocation();
  useEffect(() => { setMobileOpen(false); }, [location.pathname]);
  const checkHealth = useCallback(async () => {
    try { await api.health(); setHealth("online"); } catch { setHealth("offline"); }
  }, []);
  useEffect(() => { checkHealth(); const id = window.setInterval(checkHealth, 15000); return () => window.clearInterval(id); }, [checkHealth]);
  const nav = <>
    <div className="brand"><div className="brand-mark"><Zap size={20} fill="currentColor"/></div><div><b>TasQ</b><small>JOB OPERATIONS</small></div></div>
    <div className="nav-label">WORKSPACE</div>
    <NavLink to="/" end className={({isActive}) => `nav-link ${isActive ? "active" : ""}`}><LayoutDashboard size={18}/>Overview</NavLink>
    <NavLink to="/jobs" className={({isActive}) => `nav-link ${isActive ? "active" : ""}`}><ListFilter size={18}/>All jobs</NavLink>
    <NavLink to="/jobs/new" className={({isActive}) => `nav-link ${isActive ? "active" : ""}`}><Plus size={18}/>Submit a job</NavLink>
    <div className="nav-label nav-label-spaced">SYSTEM</div>
    <NavLink to="/health" className={({isActive}) => `nav-link ${isActive ? "active" : ""}`}><Activity size={18}/>System health</NavLink>
    <div className="sidebar-bottom"><div className="health-mini"><span className={`health-dot ${health}`}/><span>{health === "online" ? "API connected" : health === "offline" ? "API unreachable" : "Checking API…"}</span></div><div className="sidebar-foot">Built for reliable background work.<br/><span>TasQ · Local environment</span></div></div>
  </>;
  return <div className="app-shell">
    <aside className="sidebar">{nav}</aside>
    {mobileOpen && <div className="mobile-overlay" onClick={() => setMobileOpen(false)}><aside className="sidebar mobile-sidebar" onClick={e => e.stopPropagation()}>{nav}</aside></div>}
    <main className="main-area">
      <header className="topbar"><button className="mobile-menu icon-button" onClick={() => setMobileOpen(true)}><Menu size={19}/></button><div className="breadcrumbs"><span>Workspace</span><ChevronRight size={14}/><b>{location.pathname === "/" ? "Overview" : location.pathname.includes("/new") ? "Submit a job" : location.pathname.includes("/health") ? "System health" : location.pathname.includes("/jobs/") && location.pathname !== "/jobs" ? "Job details" : "All jobs"}</b></div><div className="topbar-right"><span className="environment"><span/>LOCAL ENVIRONMENT</span><div className="avatar">T</div></div></header>
      <div className="content">{children}</div>
      <footer className="footer"><span>TasQ <b>·</b> Background job operations</span><span>Connected to your local API</span></footer>
    </main>
  </div>;
}

function Dashboard() {
  const [stats, setStats] = useState<JobStats | null>(null);
  const [jobs, setJobs] = useState<Job[]>([]);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const load = useCallback(async () => {
    try {
      const [s, j] = await Promise.all([api.stats(), api.jobs({ page: 1 })]);
      setStats(s); setJobs(j.results.slice(0, 6)); setError("");
    } catch (e) { setError(e instanceof Error ? e.message : "Unable to load dashboard."); }
    finally { setLoading(false); }
  }, []);
  useEffect(() => { load(); const id = window.setInterval(load, 5000); return () => window.clearInterval(id); }, [load]);
  const counts = stats?.by_status || ({} as Record<JobStatus, number>);
  const chartData = statusOrder.map(s => ({ name: statusLabel[s], jobs: counts[s] || 0 }));
  const cards = [
    { label: "Total jobs", value: stats?.total ?? "—", icon: Boxes, tone: "blue", note: "All submitted jobs" },
    { label: "Queued", value: counts.queued ?? "—", icon: Clock3, tone: "amber", note: "Waiting to execute" },
    { label: "Running", value: counts.running ?? "—", icon: Activity, tone: "violet", note: "Currently processing" },
    { label: "Succeeded", value: counts.succeeded ?? "—", icon: CheckCircle2, tone: "green", note: "Completed successfully" },
  ];
  return <><PageTitle eyebrow="OVERVIEW" title="Good to see you." subtitle="Here's what's happening across your background jobs." action={<button className="button button-primary" onClick={() => window.location.href="/jobs/new"}><Plus size={17}/>Submit a job</button>}/>
    {error && <ErrorBanner message={error} retry={load}/>}
    <div className="stats-grid">{cards.map(c => <div className="stat-card" key={c.label}><div className="stat-top"><span>{c.label}</span><span className={`stat-icon ${c.tone}`}><c.icon size={18}/></span></div><div className="stat-value">{loading ? <span className="skeleton" /> : c.value}</div><div className="stat-note">{c.note}</div></div>)}</div>
    <div className="dashboard-grid">
      <section className="panel chart-panel"><div className="panel-heading"><div><h2>Job status overview</h2><p>Current distribution across the queue</p></div><span className="live-label"><i/>LIVE COUNTS</span></div>
        {stats && stats.total > 0 ? <div className="chart-wrap"><ResponsiveContainer width="100%" height="100%"><AreaChart data={chartData} margin={{top:12,right:12,left:-18,bottom:0}}><defs><linearGradient id="jobsFill" x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stopColor="#5579e8" stopOpacity={0.22}/><stop offset="95%" stopColor="#5579e8" stopOpacity={0.01}/></linearGradient></defs><CartesianGrid strokeDasharray="3 3" vertical={false} stroke="#edf0f5"/><XAxis dataKey="name" axisLine={false} tickLine={false} tick={{fill:"#8b95a7",fontSize:11}}/><YAxis allowDecimals={false} axisLine={false} tickLine={false} tick={{fill:"#8b95a7",fontSize:11}}/><Tooltip contentStyle={{border:"1px solid #e8ebf2",borderRadius:10,fontSize:12}}/><Area type="monotone" dataKey="jobs" stroke="#5579e8" strokeWidth={2.5} fill="url(#jobsFill)"/></AreaChart></ResponsiveContainer></div> : <Empty title={loading ? "Loading queue metrics…" : "No jobs yet"} detail="Submit your first job to see queue activity here."/>}
        <div className="chart-legend">{statusOrder.map(s=><span key={s}><i className={`legend-dot ${s}`}/>{statusLabel[s]} <b>{counts[s] ?? 0}</b></span>)}</div>
      </section>
      <section className="panel quick-panel"><div className="panel-heading"><div><h2>Queue snapshot</h2><p>At-a-glance workload</p></div><Gauge size={19} className="muted-icon"/></div>
        <div className="queue-total"><strong>{stats?.total ?? "—"}</strong><span>Total jobs tracked</span></div>
        {statusOrder.map(s => <div className="queue-row" key={s}><div><span className={`legend-dot ${s}`}/>{statusLabel[s]}</div><b>{counts[s] ?? 0}</b></div>)}
        <NavLink to="/jobs" className="panel-link">Explore all jobs <ArrowRight size={15}/></NavLink>
      </section>
    </div>
    <section className="panel recent-panel"><div className="panel-heading"><div><h2>Recent jobs</h2><p>Latest jobs submitted to TasQ</p></div><NavLink to="/jobs" className="panel-link">View all <ArrowRight size={15}/></NavLink></div>
      {jobs.length ? <JobsTable jobs={jobs}/> : <Empty title={loading ? "Loading recent jobs…" : "Your queue is clear"} detail="Newly submitted jobs will appear here."/>}
    </section>
  </>;
}

function JobsTable({ jobs }: { jobs: Job[] }) {
  const navigate = useNavigate();
  return <div className="table-scroll"><table className="jobs-table"><thead><tr><th>JOB</th><th>TYPE</th><th>STATUS</th><th>PRIORITY</th><th>ATTEMPTS</th><th>CREATED</th><th/></tr></thead><tbody>{jobs.map(job=><tr key={job.id} onClick={()=>navigate(`/jobs/${job.id}`)}><td><span className="job-id">{shortId(job.id)}</span></td><td><span className="job-type">{job.job_type}</span></td><td><StatusBadge status={job.status}/></td><td><PriorityBadge priority={job.priority}/></td><td><span className="attempts">{job.attempts}<i>/</i>{job.max_attempts}</span></td><td className="date-cell">{relative(job.created_at)}</td><td><ChevronRight size={16} className="row-chevron"/></td></tr>)}</tbody></table></div>;
}

function JobsPage() {
  const [data, setData] = useState<Paginated<Job> | null>(null);
  const [status, setStatus] = useState("");
  const [jobType, setJobType] = useState("");
  const [search, setSearch] = useState("");
  const [page, setPage] = useState(1);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const load = useCallback(async () => {
    setLoading(true);
    try { setData(await api.jobs({ status, job_type: jobType.trim(), page })); setError(""); }
    catch(e) { setError(e instanceof Error ? e.message : "Unable to load jobs."); }
    finally { setLoading(false); }
  }, [status, jobType, page]);
  useEffect(() => { load(); }, [load]);
  const visible = useMemo(() => (data?.results || []).filter(j => `${j.id} ${j.job_type} ${j.status}`.toLowerCase().includes(search.toLowerCase())), [data, search]);
  return <><PageTitle eyebrow="WORKSPACE" title="All jobs" subtitle="Inspect, search and track every job moving through your queue." action={<NavLink to="/jobs/new" className="button button-primary"><Plus size={17}/>Submit a job</NavLink>}/>
    <section className="panel list-panel"><div className="list-toolbar"><div className="search-box"><Search size={16}/><input value={search} onChange={e=>setSearch(e.target.value)} placeholder="Search ID or job type…"/></div><div className="filters"><div className="select-wrap"><Filter size={15}/><select value={status} onChange={e=>{setStatus(e.target.value);setPage(1);}}><option value="">All statuses</option>{statusOrder.map(s=><option value={s} key={s}>{statusLabel[s]}</option>)}</select><ChevronDown size={14}/></div><input className="type-filter" value={jobType} onChange={e=>{setJobType(e.target.value);setPage(1);}} placeholder="Filter job type"/></div><button className="icon-button refresh-button" onClick={load} title="Refresh"><RefreshCw size={16}/></button></div>
      {error && <ErrorBanner message={error} retry={load}/>}
      {loading ? <div className="loading-state"><LoaderCircle className="spin"/>Loading jobs…</div> : visible.length ? <JobsTable jobs={visible}/> : <Empty title="No matching jobs" detail="Try changing your filters or submit a new job."/>}
      <div className="pagination"><span>{data ? `${data.count} total jobs` : "—"}</span><div><button className="icon-button" disabled={!data?.previous || loading} onClick={()=>setPage(p=>Math.max(1,p-1))}><ChevronLeft size={16}/></button><span>Page {page}</span><button className="icon-button" disabled={!data?.next || loading} onClick={()=>setPage(p=>p+1)}><ChevronRight size={16}/></button></div></div>
    </section>
  </>;
}

function CreateJobPage() {
  const [jobType, setJobType] = useState("demo.echo");
  const [payload, setPayload] = useState('{\n  "message": "Hello from TasQ"\n}');
  const [priority, setPriority] = useState("5");
  const [maxAttempts, setMaxAttempts] = useState("3");
  const [runAt, setRunAt] = useState("");
  const [error, setError] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const navigate = useNavigate();
  async function submit(e: React.FormEvent) {
    e.preventDefault(); setError("");
    let parsed: unknown;
    try { parsed = JSON.parse(payload); } catch { setError("Payload must be valid JSON."); return; }
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) { setError("Payload must be a JSON object."); return; }
    setSubmitting(true);
    try {
      const body: {job_type:string;payload:Record<string,unknown>;priority:number;max_attempts:number;run_at?:string} = {
        job_type: jobType.trim(), payload: parsed as Record<string,unknown>, priority: Number(priority), max_attempts: Number(maxAttempts)
      };
      if (runAt) body.run_at = new Date(runAt).toISOString();
      const job = await api.createJob(body, crypto.randomUUID());
      navigate(`/jobs/${job.id}`, { state: { created: true } });
    } catch(e) { setError(e instanceof Error ? e.message : "Unable to submit job."); }
    finally { setSubmitting(false); }
  }
  return <><PageTitle eyebrow="NEW TASK" title="Submit a job" subtitle="Queue a unit of background work for your TasQ workers."/>
    <div className="form-layout"><form className="panel job-form" onSubmit={submit}><div className="form-section-title"><div className="form-section-icon"><Terminal size={17}/></div><div><h2>Job configuration</h2><p>Choose a handler and configure its input.</p></div></div>
      {error && <ErrorBanner message={error}/>}
      <label className="field"><span>Job type <b>*</b></span><input required maxLength={100} pattern="[a-z0-9_.-]+" value={jobType} onChange={e=>setJobType(e.target.value)} placeholder="e.g. demo.echo"/><small>Must match a registered handler. Try demo.echo, demo.sleep, demo.flaky or demo.fail.</small></label>
      <label className="field"><span>Payload <b>*</b><em>JSON object</em></span><div className="code-editor"><div className="editor-top"><span><FileJson size={14}/> payload.json</span><span>JSON</span></div><textarea spellCheck={false} value={payload} onChange={e=>setPayload(e.target.value)} rows={8}/></div><small>Input data passed to the selected job handler.</small></label>
      <div className="field-row"><label className="field"><span>Priority</span><select value={priority} onChange={e=>setPriority(e.target.value)}><option value="0">Low</option><option value="5">Normal</option><option value="10">High</option></select></label><label className="field"><span>Maximum attempts</span><input type="number" min="1" max="20" value={maxAttempts} onChange={e=>setMaxAttempts(e.target.value)}/><small>1–20 attempts</small></label></div>
      <label className="field"><span>Schedule <em>Optional</em></span><input type="datetime-local" value={runAt} onChange={e=>setRunAt(e.target.value)}/><small>Leave empty to make the job eligible to run immediately.</small></label>
      <div className="form-actions"><button type="button" className="button button-quiet" onClick={()=>navigate("/jobs")}>Cancel</button><button className="button button-primary" disabled={submitting}>{submitting ? <LoaderCircle className="spin" size={16}/> : <Plus size={17}/>} {submitting ? "Submitting…" : "Submit job"}</button></div>
    </form>
    <aside className="form-aside"><div className="info-card"><div className="info-icon"><ShieldCheck size={19}/></div><h3>Safe submission</h3><p>TasQ sends an idempotency key with each submission to protect against accidental duplicate requests.</p></div><div className="info-card"><div className="info-icon purple"><Timer size={19}/></div><h3>Retry handling</h3><p>Failed executions follow the backend's configured retry and backoff policy.</p></div><div className="info-card"><div className="info-icon green"><Code2 size={19}/></div><h3>Demo handlers</h3><p><code>demo.echo</code> · <code>demo.sleep</code> · <code>demo.flaky</code> · <code>demo.fail</code></p></div></aside></div>
  </>;
}

function JobDetailsPage() {
  const { id = "" } = useParams();
  const [job, setJob] = useState<Job | null>(null);
  const [error, setError] = useState("");
  const [copied, setCopied] = useState(false);
  const [loading, setLoading] = useState(true);
  const load = useCallback(async () => {
    try { setJob(await api.job(id)); setError(""); }
    catch(e) { setError(e instanceof Error ? e.message : "Unable to load job."); }
    finally { setLoading(false); }
  }, [id]);
  useEffect(() => { load(); const timer = window.setInterval(load, 4000); return () => window.clearInterval(timer); }, [load]);
  async function copyId() { await navigator.clipboard.writeText(id); setCopied(true); window.setTimeout(()=>setCopied(false),1600); }
  return <><PageTitle eyebrow="JOB INSPECTOR" title="Job details" subtitle="Inspect execution state, input, output and retry information." action={<NavLink to="/jobs" className="button button-quiet"><ChevronLeft size={16}/>Back to jobs</NavLink>}/>
    {error && <ErrorBanner message={error} retry={load}/>}
    {loading && !job ? <div className="loading-state"><LoaderCircle className="spin"/>Loading job…</div> : job && <><div className="detail-hero panel"><div className="detail-id"><div className="detail-icon"><Cpu size={20}/></div><div><div className="eyebrow">JOB IDENTIFIER</div><div className="id-line"><strong>{shortId(job.id)}</strong><button className="icon-button tiny" onClick={copyId} title="Copy full ID">{copied ? <Check size={14}/> : <Copy size={14}/>}</button></div></div></div><div className="detail-hero-right"><StatusBadge status={job.status}/><PriorityBadge priority={job.priority}/></div></div>
      <div className="detail-stats"><div className="mini-stat"><span>Attempts</span><strong>{job.attempts} <small>/ {job.max_attempts}</small></strong></div><div className="mini-stat"><span>Job type</span><strong className="mini-type">{job.job_type}</strong></div><div className="mini-stat"><span>Created</span><strong>{dateTime(job.created_at)}</strong></div><div className="mini-stat"><span>Last updated</span><strong>{relative(job.updated_at)}</strong></div></div>
      <div className="detail-grid"><div className="detail-main"><section className="panel detail-panel"><div className="panel-heading"><div><h2>Payload</h2><p>Input provided when this job was submitted</p></div><FileJson size={18} className="muted-icon"/></div><pre className="json-block">{JSON.stringify(job.payload, null, 2)}</pre></section>
        <section className="panel detail-panel"><div className="panel-heading"><div><h2>Execution output</h2><p>{job.status === "succeeded" ? "Handler result" : job.status === "dead" || job.status === "failed" ? "Failure information" : "Output will appear when processing completes"}</p></div></div>{job.result !== null && job.result !== undefined ? <pre className="json-block">{JSON.stringify(job.result, null, 2)}</pre> : job.error ? <div className="error-output"><CircleAlert size={16}/>{job.error}</div> : <div className="muted-placeholder"><Clock3 size={17}/>No output recorded yet.</div>}</section></div>
        <aside className="detail-side"><section className="panel detail-panel"><div className="panel-heading"><div><h2>Lifecycle</h2><p>Execution timestamps</p></div></div><div className="timeline"><div className="timeline-item done"><i/><div><b>Created</b><span>{dateTime(job.created_at)}</span></div></div><div className={`timeline-item ${job.started_at ? "done" : ""}`}><i/><div><b>Started</b><span>{dateTime(job.started_at)}</span></div></div><div className={`timeline-item ${job.finished_at ? "done" : ""}`}><i/><div><b>Finished</b><span>{dateTime(job.finished_at)}</span></div></div></div></section>
          <section className="panel detail-panel"><div className="panel-heading"><div><h2>Retry policy</h2><p>Configured execution limit</p></div></div><div className="retry-count"><strong>{job.attempts}</strong><span>attempts used</span><b>{Math.max(0,job.max_attempts-job.attempts)} remaining</b></div><div className="attempt-track"><span style={{width:`${Math.min(100,job.max_attempts ? job.attempts/job.max_attempts*100 : 0)}%`}}/></div><div className="meta-row"><span>Next eligible run</span><b>{dateTime(job.run_at)}</b></div></section>
          <section className="panel detail-panel"><h2 className="small-panel-title">Request metadata</h2><div className="meta-row"><span>Priority</span><PriorityBadge priority={job.priority}/></div><div className="meta-row"><span>Idempotency key</span><b className="meta-value">{job.idempotency_key || "Not supplied"}</b></div><div className="meta-row"><span>Updated</span><b>{dateTime(job.updated_at)}</b></div></section></aside></div></>}
  </>;
}

function HealthPage() {
  const [apiState, setApiState] = useState<"checking"|"online"|"offline">("checking");
  const [lastChecked, setLastChecked] = useState<Date | null>(null);
  const [error, setError] = useState("");
  const [stats, setStats] = useState<JobStats | null>(null);
  const check = useCallback(async () => {
    try { await api.health(); setApiState("online"); setError(""); }
    catch(e) { setApiState("offline"); setError(e instanceof Error ? e.message : "Health check failed."); }
    try { setStats(await api.stats()); } catch { setStats(null); }
    setLastChecked(new Date());
  }, []);
  useEffect(() => { check(); const id=window.setInterval(check,10000); return ()=>window.clearInterval(id); }, [check]);
  return <><PageTitle eyebrow="SYSTEM" title="System health" subtitle="A clear view of the API connection and the metrics currently exposed by TasQ." action={<button className="button button-quiet" onClick={check}><RefreshCw size={16}/>Refresh checks</button>}/>
    {error && <ErrorBanner message={error}/>}
    <div className="health-grid"><section className="panel health-card"><div className="health-card-top"><div className="health-large-icon"><Server size={22}/></div><span className={`health-pill ${apiState}`}>{apiState === "online" ? "Operational" : apiState === "offline" ? "Unavailable" : "Checking"}</span></div><h2>TasQ API</h2><p>Django REST API and database health endpoint.</p><div className="health-card-foot"><span>GET /healthz</span><b>{apiState === "online" ? "Connected" : apiState === "offline" ? "No response" : "Checking…"}</b></div></section>
      <section className="panel health-card"><div className="health-card-top"><div className="health-large-icon purple"><Activity size={22}/></div><span className="health-pill info">API metric</span></div><h2>Job statistics</h2><p>Aggregate counts returned by the stats endpoint.</p><div className="health-card-foot"><span>GET /api/v1/jobs/stats/</span><b>{stats ? `${stats.total} jobs` : "Unavailable"}</b></div></section>
    </div>
    <section className="panel health-note"><div className="note-icon"><CircleAlert size={19}/></div><div><h3>Worker and broker visibility</h3><p>The current backend exposes API/database health and job counts, but does not expose dedicated Redis, worker or relay health endpoints. This dashboard intentionally does not infer worker health from the API response.</p></div></section>
    <div className="last-checked">Last checked: {lastChecked ? lastChecked.toLocaleTimeString() : "—"}</div>
  </>;
}

export default function App() {
  return <Shell><Routes><Route path="/" element={<Dashboard/>}/><Route path="/jobs" element={<JobsPage/>}/><Route path="/jobs/new" element={<CreateJobPage/>}/><Route path="/jobs/:id" element={<JobDetailsPage/>}/><Route path="/health" element={<HealthPage/>}/><Route path="*" element={<Dashboard/>}/></Routes></Shell>;
}
