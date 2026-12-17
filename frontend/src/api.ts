import type { Job, JobStats, Paginated } from "./types";

const API_BASE = (import.meta.env.VITE_API_BASE_URL || "").replace(/\/$/, "");

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let response: Response;
  try {
    response = await fetch(`${API_BASE}${path}`, {
      ...init,
      headers: { "Content-Type": "application/json", ...(init?.headers || {}) },
    });
  } catch {
    throw new Error(`Cannot reach the TasQ API at ${API_BASE}. Check that the backend is running.`);
  }
  if (!response.ok) {
    let message = `Request failed (${response.status})`;
    try {
      const body = await response.json();
      message = typeof body.detail === "string" ? body.detail : JSON.stringify(body);
    } catch { /* keep fallback */ }
    throw new Error(message);
  }
  return response.json() as Promise<T>;
}

export const api = {
  health: () => request<{ status: string }>("/healthz"),
  stats: () => request<JobStats>("/api/v1/jobs/stats/"),
  jobs: (params: { status?: string; job_type?: string; page?: number } = {}) => {
    const query = new URLSearchParams();
    Object.entries(params).forEach(([key, value]) => {
      if (value !== undefined && value !== "") query.set(key, String(value));
    });
    return request<Paginated<Job>>(`/api/v1/jobs/${query.size ? `?${query}` : ""}`);
  },
  job: (id: string) => request<Job>(`/api/v1/jobs/${encodeURIComponent(id)}/`),
  createJob: (body: { job_type: string; payload: Record<string, unknown>; priority: number; max_attempts: number; run_at?: string }, key: string) =>
    request<Job>("/api/v1/jobs/", {
      method: "POST",
      headers: { "Idempotency-Key": key },
      body: JSON.stringify(body),
    }),
};
