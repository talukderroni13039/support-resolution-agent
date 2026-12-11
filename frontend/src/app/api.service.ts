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
  /** Model calls made by the agent loop; the rest is the query-analysis call. */
  agent_llm_calls?: number;
  input_tokens: number;
  output_tokens: number;
  cost_usd: number;
  latency_ms: number;
}

export interface TraceStep {
  step: number;
  type: 'model_call' | 'tool_call' | 'guard' | 'analysis';
  /** Set on a tool call whose outside system was retried. */
  attempts?: number;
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

export interface PendingAction {
  id: string;
  tool: string;
  summary: string;
  expires_at: string | null;
}

export interface TicketBrief {
  ticket_number: string;
  type: string;
  status: string;
}

export interface SessionMessages extends SessionInfo {
  messages: ChatMessage[];
  pending_action: PendingAction | null;
}

export interface ChatReply {
  session_id: string;
  /** Null when code resolved a yes / no without calling the model. */
  run_id: string | null;
  response_type: string;
  outcome: string | null;
  reply: string;
  pending_action: PendingAction | null;
  ticket: TicketBrief | null;
  exit_reason: string;
  usage: Usage;
  /** From query analysis; null when a plain yes / no was resolved without it. */
  standalone_query?: string | null;
  intent?: string | null;
  validation?: Validation | null;
  trace: TraceStep[] | null;
}

export interface Validation {
  passed: boolean;
  repaired: boolean;
  issues: { check: string; detail: string; action: string }[];
  latency_ms: number;
}

export interface Analysis {
  standalone_query?: string;
  intent?: string;
  in_scope?: boolean;
  order_number?: string | null;
  reason?: string;
  status: string;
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
  analysis?: Analysis | null;
  validation?: Validation | null;
  timings?: { analyze_ms: number; act_ms: number; validate_ms: number };
}

export type InspectionResult = 'received_ok' | 'received_not_ok' | 'not_received';

export interface StaffTicket extends TicketBrief {
  /** For a return the bot started: label_sent (waiting for the parcel), received, declined, not_received. */
  return_status: string | null;
  summary: string;
  customer: Customer;
  order_number: string | null;
  proposed_action: { action: string; amount?: number } | null;
  resolved_by: string | null;
  created_at: string | null;
  resolved_at: string | null;
}

export interface TicketDetail extends StaffTicket {
  draft_reply: string | null;
  final_reply: string | null;
  resolution_note: string | null;
  order: {
    order_number: string;
    status: string;
    delivered_at: string | null;
    days_since_delivery: number | null;
    item: { product: string; size: string; price_paid: number; is_final_sale: boolean; return_status: string } | null;
  } | null;
  conversation: ChatMessage[];
  refunds: { amount: number; approved_by: string }[];
  returns: { label_code: string; status: string; reason: string }[];
  events: { actor: string; event: string; created_at: string | null }[];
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

  sendMessage(sessionId: string, message: string, customerId: string): Observable<ChatReply> {
    // The customer is sent so the API can refuse a session that belongs to someone else.
    return this.post<ChatReply>('/chat/messages', {
      session_id: sessionId,
      message,
      include_trace: false,
      customer_id: customerId,
    });
  }

  getRun(runId: string): Observable<RunTrace> {
    return this.get<RunTrace>(`/runs/${encodeURIComponent(runId)}`);
  }

  listTickets(status: string): Observable<StaffTicket[]> {
    const query = status ? `?status=${encodeURIComponent(status)}` : '';
    return this.get<{ tickets: StaffTicket[] }>(`/staff/tickets${query}`).pipe(map((data) => data.tickets));
  }

  getTicket(ticketNumber: string): Observable<TicketDetail> {
    return this.get<TicketDetail>(`/staff/tickets/${encodeURIComponent(ticketNumber)}`);
  }

  approveTicket(ticketNumber: string, staffName: string, finalReply: string): Observable<TicketDetail> {
    return this.post<TicketDetail>(`/staff/tickets/${encodeURIComponent(ticketNumber)}/approve`, {
      staff_name: staffName,
      final_reply: finalReply,
    });
  }

  inspectReturn(ticketNumber: string, staffName: string, result: InspectionResult, note: string): Observable<TicketDetail> {
    return this.post<TicketDetail>(`/staff/tickets/${encodeURIComponent(ticketNumber)}/inspect-return`, {
      staff_name: staffName,
      result,
      note: note || null,
    });
  }

  rejectTicket(ticketNumber: string, staffName: string, note: string, finalReply: string): Observable<TicketDetail> {
    return this.post<TicketDetail>(`/staff/tickets/${encodeURIComponent(ticketNumber)}/reject`, {
      staff_name: staffName,
      note,
      final_reply: finalReply,
    });
  }
}
