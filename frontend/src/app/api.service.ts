import { HttpClient, HttpErrorResponse } from '@angular/common/http';
import { Injectable, InjectionToken, inject } from '@angular/core';
import { Observable, catchError, map, throwError } from 'rxjs';

/** Where the backend lives. Override in tests or when the API runs elsewhere. */
export const API_BASE_URL = new InjectionToken<string>('API_BASE_URL', {
  providedIn: 'root',
  factory: () => 'http://localhost:8000/api/v1',
});

export interface Customer {
  id: string;
  name: string;
  email: string;
}

export interface ChatMessage {
  id: string;
  role: 'customer' | 'assistant' | 'staff' | 'system';
  content: string;
  response_type: string | null;
  run_id: string | null;
  created_at: string | null;
}

export interface Usage {
  llm_calls: number;
  input_tokens: number;
  output_tokens: number;
  cost_usd: number;
  latency_ms: number;
}

export interface TraceStep {
  step: number;
  type: 'model_call' | 'tool_call';
  name: string;
  input: unknown;
  output: unknown;
  status: string;
  error: string | null;
  latency_ms: number | null;
  input_tokens: number | null;
  output_tokens: number | null;
  cost_usd: number | null;
}

export interface SessionInfo {
  session_id: string;
  customer: Customer;
}

export interface SessionMessages extends SessionInfo {
  messages: ChatMessage[];
  pending_action: unknown | null;
}

export interface ChatReply {
  session_id: string;
  run_id: string;
  response_type: string;
  outcome: string | null;
  reply: string;
  exit_reason: string;
  usage: Usage;
  trace: TraceStep[] | null;
}

export interface RunTrace {
  run_id: string;
  runner: string;
  model: string;
  status: string;
  outcome: string | null;
  exit_reason: string;
  steps: TraceStep[];
  usage: Usage;
}

interface Envelope<T> {
  success: boolean;
  data: T;
  error?: { code: string; message: string };
}

/** An API failure with the backend's stable error code. */
export class ApiError extends Error {
  constructor(
    readonly code: string,
    message: string,
    readonly status: number,
  ) {
    super(message);
  }
}

function toApiError(error: HttpErrorResponse): Observable<never> {
  const body = error.error as Envelope<unknown> | null;
  if (body && typeof body === 'object' && body.error) {
    return throwError(() => new ApiError(body.error!.code, body.error!.message, error.status));
  }
  const message =
    error.status === 0
      ? 'Cannot reach the backend. Is it running on http://localhost:8000?'
      : `Request failed (${error.status}).`;
  return throwError(() => new ApiError('NETWORK_ERROR', message, error.status));
}

@Injectable({ providedIn: 'root' })
export class ApiService {
  private readonly http = inject(HttpClient);
  private readonly base = inject(API_BASE_URL);

  private get<T>(path: string): Observable<T> {
    return this.http.get<Envelope<T>>(this.base + path).pipe(
      map((envelope) => envelope.data),
      catchError(toApiError),
    );
  }

  private post<T>(path: string, body: unknown): Observable<T> {
    return this.http.post<Envelope<T>>(this.base + path, body).pipe(
      map((envelope) => envelope.data),
      catchError(toApiError),
    );
  }

  listCustomers(): Observable<Customer[]> {
    return this.get<{ customers: Customer[] }>('/demo/customers').pipe(map((data) => data.customers));
  }

  createSession(customerId: string): Observable<SessionInfo> {
    return this.post<SessionInfo>('/chat/sessions', { customer_id: customerId });
  }

  getMessages(sessionId: string): Observable<SessionMessages> {
    return this.get<SessionMessages>(`/chat/sessions/${encodeURIComponent(sessionId)}/messages`);
  }

  sendMessage(sessionId: string, message: string): Observable<ChatReply> {
    return this.post<ChatReply>('/chat/messages', { session_id: sessionId, message, include_trace: false });
  }

  getRun(runId: string): Observable<RunTrace> {
    return this.get<RunTrace>(`/runs/${encodeURIComponent(runId)}`);
  }
}
