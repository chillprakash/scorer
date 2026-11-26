// Client for spec/api.yaml. The dev server proxies /v1 to the API on 4820.
export interface Evidence { ref: string; tool: string; sql?: string; columns?: string[]; rows?: unknown[][]; error?: string }
export interface Usage { input_tokens: number; output_tokens: number; llm_calls?: number; inr: number; ms: number }
export interface Answer {
  trace_id: string; conversation_id: string; question: string;
  kind: 'answer' | 'clarify' | 'refuse' | 'error'; text: string; grounded: boolean;
  evidence: Evidence[]; model?: string; usage: Usage;
}
export interface Stats {
  window_hours: number; questions: number; by_kind: Record<string, number>; grounded_rate: number | null;
  thumbs_down_rate: number | null; inr_total: number; inr_per_question: number | null;
  latency_ms: { p50: number | null; p95: number | null; mean: number | null };
  by_model: Record<string, { questions: number; inr: number }>;
}

async function call<T>(method: string, path: string, body?: unknown): Promise<T> {
  const r = await fetch(path, { method, headers: body ? { 'content-type': 'application/json' } : {}, body: body ? JSON.stringify(body) : undefined });
  if (!r.ok) {
    const p = await r.json().catch(() => ({ title: r.statusText }));
    throw new Error(p.title ?? `HTTP ${r.status}`);
  }
  return r.status === 204 ? (undefined as T) : r.json();
}

export const api = {
  ask: (question: string, conversation_id?: string) => call<Answer>('POST', '/v1/ask', { question, conversation_id }),
  feedback: (trace_id: string, rating: 'up' | 'down') => call<void>('POST', '/v1/feedback', { trace_id, rating }),
  stats: (hours = 24) => call<Stats>('GET', `/v1/stats?hours=${hours}`),
  evals: () => fetch('/evals.json').then((r) => r.json()),
};
